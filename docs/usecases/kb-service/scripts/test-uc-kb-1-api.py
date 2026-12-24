# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-kb-1 a sync survives a stopped server, api layer: docs/usecases/kb-service/a-sync-survives-a-stopped-worker.md,
steps 3 and 4, and the queued run the restart proof rests on. A script on the runner's target cannot stop a server or
end a job's lease, so the takeover itself (step 2) is proved by services/kb-service/tests/test_durable_jobs.py."""

from __future__ import annotations

from usecase_harness import check, client, data, finish, person, scratch, until

PAGES = 20


def main() -> None:
    with scratch() as run, client("kb", "admin", run) as k, client("documents", "admin") as documents:
        base = data(k.post("/v1/knowledge-bases", json={"name": run.name("policies"), "owner": person("admin")}))
        body = {"type": "text", "name": run.name("policy-pages"), "kbIds": [base["id"]]}
        src = data(k.post("/v1/sources", json=body))
        for n in range(PAGES):
            page = {"name": f"policy-{n}", "title": f"Policy {n}", "text": f"## Policy {n}\n\nRule {n} applies."}
            data(k.post(f"/v1/sources/{src['id']}/items", json=page))

        asked = k.post(f"/v1/sources/{src['id']}/sync", json={"full": True})
        queued = data(asked)

        def ended() -> dict | None:
            found = data(k.get(f"/v1/sync-runs/{queued['id']}"))
            return found if found["status"] not in ("queued", "running") else None

        done = until(ended, 300)
        check(
            "1 a sync is answered with its end or as queued, and ends success with nobody asking again",
            (asked.status_code, queued["status"]) in ((200, "success"), (202, "queued")) and bool(done) and done["status"] == "success",
            {"answered": asked.status_code, "as": queued["status"], "ended": done},
        )
        listed = data(k.get(f"/v1/knowledge-bases/{base['id']}/documents", params={"pageSize": 100}))["data"]
        check(
            "3 the base holds the 20 documents, each indexed and none twice",
            sorted(d["title"] for d in listed) == sorted(f"Policy {n}" for n in range(PAGES))
            and {d["status"] for d in listed} == {"indexed"},
            [(d["title"], d["status"]) for d in listed],
        )
        keys = {
            "knowledge_jobs": [p["key"] for p in k.get("/health/background").json()["processes"]],
            "document_jobs": [p["key"] for p in documents.get("/health/background").json()["processes"]],
        }
        check(
            "4 each service lists its job runner once on /health/background",
            all(found.count(key) == 1 for key, found in keys.items()),
            keys,
        )
    finish()


if __name__ == "__main__":
    main()
