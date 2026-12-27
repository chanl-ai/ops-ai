"""uc-1008, api layer: docs/usecases/kb-service/a-source-whose-document-failed-to.md. Runs on a local stack or staging,
as the builder account, with real reading of real files; it makes a base and files under the run's own name and
`scratch()` deletes them at the end, also when a step fails. Each check is what the overview and the source page show:
the source's health and failed count, the base's health and the index job's counts."""

from __future__ import annotations

import time
from typing import Any

import httpx
import real_documents as docs
from usecase_harness import check, client, data, finish, person, put_in_files, scratch

LOCKED = "salary-bands-locked.pdf"
GOOD = "member-support-faq.txt"


def overview(k: httpx.Client, kb: str) -> dict[str, Any]:
    """The base overview: its health, the sources it reads with each one's health, and its index jobs."""
    return data(k.get(f"/v1/knowledge-bases/{kb}"))


def settled(k: httpx.Client, kb: str, names: set[str]) -> dict[str, dict[str, Any]]:
    """Waits until every named file is indexed or failed, as the Documents tab shows it."""
    rows: dict[str, dict[str, Any]] = {}
    for _ in range(40):
        rows = {d["path"]: d for d in data(k.get(f"/v1/knowledge-bases/{kb}/documents"))["data"]}
        if all(rows.get(n, {}).get("status") in ("indexed", "failed") for n in names):
            return rows
        time.sleep(5)
    return rows


def last_run(k: httpx.Client, source: str) -> dict[str, Any]:
    """The source's newest sync run, as its Runs tab lists it."""
    runs = data(k.get(f"/v1/sources/{source}/runs"))
    listed = runs["data"] if isinstance(runs, dict) else runs
    return listed[0] if listed else {}


def main() -> None:
    with scratch() as run, client("files", "builder", run) as fl, client("kb", "builder", run) as k:
        try:
            kb = data(k.post("/v1/knowledge-bases", json={"name": run.name("Payroll policies"), "owner": person("builder")}))["id"]
            ids = [
                put_in_files(fl, GOOD, docs.faq(), mime="text/plain"),
                put_in_files(fl, LOCKED, docs.locked_pdf(), mime="application/pdf"),
            ]
            k.post(f"/v1/knowledge-bases/{kb}/documents", json={"fileIds": ids}).raise_for_status()
            rows = settled(k, kb, {GOOD, LOCKED})
            check("1 the FAQ is indexed and the locked PDF failed", (rows.get(GOOD, {}).get("status"), rows.get(LOCKED, {}).get("status")) == ("indexed", "failed"), {n: r.get("status") for n, r in rows.items()})

            seen = overview(k, kb)
            link = (seen.get("attached") or [{}])[0]
            source = link.get("source") or {}
            health = source.get("health") or {}
            # 2 The source row reads Degraded with the count, while the base reads Degraded: the same failure in both places.
            check("2 the source says degraded with 1 failed document, matching the base", (health.get("degraded"), source.get("itemsFailed"), seen.get("health")) == (True, 1, "degraded"), {"health": health, "itemsFailed": source.get("itemsFailed"), "base": seen.get("health")})
            # 3 The source's state stays healthy: its sync ran; only a document failed.
            check("3 the source's state stays healthy, not failing", health.get("state") == "healthy" and "failingSince" not in health, health)

            # 4 The read ended after the sync: the sync's run counts it failed and no longer reading.
            counts = last_run(k, link.get("sourceId", "")).get("counts") or {}
            check("4 the run counts the late failure: Failed 1, Reading 0", (counts.get("failed"), counts.get("reading", 0)) == (1, 0), counts)
            jobs = seen.get("jobs") or []
            check("5 the base's index job shows Failed 1", any(j.get("failed") == 1 for j in jobs), jobs)

            # 6 A readable copy under the same name replaces the failed one, and both read Healthy again.
            fixed = put_in_files(fl, LOCKED, docs.policy(), mime="application/pdf")
            k.post(f"/v1/knowledge-bases/{kb}/documents", json={"fileIds": [fixed]}).raise_for_status()
            settled(k, kb, {LOCKED})
            after = overview(k, kb)
            again = ((after.get("attached") or [{}])[0].get("source") or {}).get("health") or {}
            check("6 after a readable copy the source is not degraded and the base is healthy", (again.get("degraded"), after.get("health")) == (False, "healthy"), {"health": again, "base": after.get("health")})
        finally:
            # Adding files makes sources the base keeps after it is deleted; a file a source still reads refuses
            # deletion (409), so they are tracked here and go first.
            for s in (data(k.get("/v1/sources", params={"limit": 200})) or {}).get("data", []):
                if s.get("name", "").startswith(run.prefix):
                    run.track(k, f"/v1/sources/{s['id']}")

    finish()


main()
