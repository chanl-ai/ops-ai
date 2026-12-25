"""uc-1310 see a failed job and try it again from one page, sdk layer:
docs/usecases/knowledge/see-a-failed-job-and-try-it-again.md.

The Python SDK's `jobs` (list, get, retry, cancel, counts) on the stack of docs/usecases/lib/jobs_stack.py, as James,
the other team's builder and the workspace admin. Workflow runs only; steps 9 and 10 are the api and cli layers'."""

# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false

from __future__ import annotations

import json
import sys
from typing import Any

from jobs_stack import B_TEAM, NOTICE, REFUND, REPLY_SECRET, Stack, jobs_stack, publish_workflow, start
from usecase_harness import AGENTS_PORT, PLATFORM_PORT, ROOT, check, finish, local_url, until

sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))
from ops_ai import OpsAI
from ops_ai.errors import NotFound


def as_person(headers: dict[str, str]) -> OpsAI:
    return OpsAI(
        base_url=local_url(PLATFORM_PORT),
        services={"platform": local_url(PLATFORM_PORT), "agents": local_url(AGENTS_PORT)},
        access_token=headers["Authorization"].removeprefix("Bearer "),
        team=headers["X-Team-Id"],
    )


def becomes(ops: OpsAI, job_id: str, state: str) -> dict[str, Any]:
    until(lambda: ops.jobs.get(job_id)["state"] == state, 120)
    return ops.jobs.get(job_id)


def not_found(call: Any) -> bool:
    try:
        call()
    except NotFound:
        return True
    return False


def steps(s: Stack) -> None:
    james, other, admin = (as_person(s.people[who]) for who in ("james", "other", "admin"))

    s.refunds.hold()
    run = start(s.api, REFUND["id"], s.people["james"])
    listed = {j["id"]: j for j in james.jobs.list(page_size=100)["data"]}
    job = listed.get(run) or {}
    check(
        "1 jobs.list holds the slow run, waiting or running, with its name, team A and the member",
        job.get("state") in ("waiting", "running")
        and (job["subject"]["name"], job["teamName"], job["startedBy"]["name"])
        == ("Refund", "Operations", "James Richardson"),
        job or listed,
    )
    s.refunds.release.set()
    done = becomes(james, run, "done")
    check("2 it ends done with its finish time", done["state"] == "done" and done["finishedAt"], done)

    before = james.jobs.counts()["failed"]
    s.refunds.mode = "fail"
    failed = start(s.api, REFUND["id"], s.people["james"])
    broke = becomes(james, failed, "failed")
    shown = json.dumps([broke, james.jobs.list(page_size=100)])
    check(
        "3 a failed run has a sentence and no text of the reply",
        broke["state"] == "failed" and len(broke["error"]["message"].split()) >= 4 and REPLY_SECRET not in shown,
        broke,
    )
    up = james.jobs.counts()["failed"]

    s.refunds.mode = "ok"
    total = james.jobs.list(page_size=100)["pagination"]["total"]
    hits = s.refunds.hits
    james.jobs.retry(failed)
    again = becomes(james, failed, "done")
    check(
        "4 jobs.retry takes the same run to done, with no second run",
        again["state"] == "done"
        and s.refunds.hits == hits + 1
        and james.jobs.list(page_size=100)["pagination"]["total"] == total,
        again,
    )
    down = james.jobs.counts()["failed"]
    check(
        "6 jobs.counts goes up by one with the failure and down by one once it is done",
        up == before + 1 and down == up - 1,
        {"before": before, "up": up, "down": down},
    )

    s.refunds.hold()
    hits = s.refunds.hits
    stopped = start(s.api, REFUND["id"], s.people["james"])
    until(lambda: s.refunds.hits > hits, 120)
    james.jobs.cancel(stopped)
    s.refunds.release.set()
    cancelled = becomes(james, stopped, "cancelled")
    check(
        "5 jobs.cancel stops a running job, which then offers no try again",
        cancelled["state"] == "cancelled" and cancelled["canRetry"] is False,
        cancelled,
    )

    s.refunds.mode = "fail"
    left = start(s.api, REFUND["id"], s.people["james"])
    becomes(james, left, "failed")
    s.refunds.mode = "ok"
    publish_workflow(s.api, NOTICE, s.people["other"])
    theirs = start(s.api, NOTICE["id"], s.people["other"])
    becomes(other, theirs, "done")
    mine = {run, failed, stopped, left}
    seen = {j["id"] for j in other.jobs.list(page_size=100)["data"]}
    refused = [not_found(lambda: other.jobs.get(left)), not_found(lambda: other.jobs.retry(left))]
    check(
        "7 the other team lists none of them, and get and retry raise NotFound",
        theirs in seen and not seen & mine and all(refused) and james.jobs.get(left)["state"] == "failed",
        {"seen": sorted(seen), "not found": refused},
    )

    every = admin.jobs.list(team="all", page_size=100)["data"]
    ids = [j["id"] for j in every]
    first, second = ([j["id"] for j in admin.jobs.list(team="all", page=n, page_size=2)["data"]] for n in (1, 2))
    check(
        "8 team all lists A and B newest first, and page 2 repeats nothing",
        mine | {theirs} <= set(ids)
        and {"team_ops", B_TEAM} <= {j["teamId"] for j in every}
        and every == sorted(every, key=lambda j: (j["queuedAt"], j["id"]), reverse=True)
        and first + second == ids[:4],
        {"teams": sorted({str(j["teamId"]) for j in every}), "pages": [first, second], "all": ids},
    )


with jobs_stack() as stack:
    steps(stack)
finish()
