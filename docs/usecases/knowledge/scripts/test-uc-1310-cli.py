"""uc-1310 see a failed job and try it again from one page, cli layer:
docs/usecases/knowledge/see-a-failed-job-and-try-it-again.md.

`opsai jobs list|show|retry|cancel` as a person runs them, each person's sign-in saved as a profile, on the stack of
docs/usecases/lib/jobs_stack.py. Step 10 compares `opsai jobs list --state failed` with the route the page reads."""

# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from jobs_stack import NOTICE, REFUND, REPLY_SECRET, Stack, jobs_stack, need, publish_workflow, start
from usecase_harness import AGENTS_PORT, PLATFORM_PORT, ROOT, check, finish, local_url, until

# The command line of this checkout.
SDK = str(ROOT / "sdk" / "python" / "src")


def profiles(people: dict[str, dict[str, str]], folder: Path) -> dict[str, str]:
    """A saved sign-in file with a profile per person, and the environment a command reads it from."""
    services = {"platform": local_url(PLATFORM_PORT), "agents": local_url(AGENTS_PORT)}
    saved = {
        who: {
            "baseUrl": services["platform"],
            "services": services,
            "accessToken": headers["Authorization"].removeprefix("Bearer "),
            "team": headers["X-Team-Id"],
        }
        for who, headers in people.items()
    }
    config = folder / "config.json"
    config.write_text(json.dumps({"current": "james", "profiles": saved}))
    env = {k: v for k, v in os.environ.items() if not k.startswith("OPS_")}
    return env | {"OPS_CONFIG": str(config), "PYTHONPATH": SDK}


def steps(s: Stack, env: dict[str, str]) -> None:
    def opsai(who: str, *args: str) -> subprocess.CompletedProcess[str]:
        argv = ["uv", "run", "opsai", "jobs", *args, "--profile", who]
        return subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True, timeout=120, check=False)

    def shown(who: str, job_id: str) -> dict[str, Any]:
        out = opsai(who, "show", job_id, "--json")
        return json.loads(out.stdout) if out.returncode == 0 else {"error": out.stderr, "exit": out.returncode}

    def becomes(job_id: str, state: str) -> dict[str, Any]:
        until(lambda: shown("james", job_id).get("state") == state, 120)
        return shown("james", job_id)

    def route(state: str) -> list[dict[str, Any]]:
        params = {"state": state, "pageSize": 100}
        return need(s.public.get("/v1/jobs", params=params, headers=s.people["james"]), "the jobs list")["data"]

    fine = start(s.api, REFUND["id"], s.people["james"])
    becomes(fine, "done")
    s.refunds.mode = "fail"
    failed = start(s.api, REFUND["id"], s.people["james"])
    broke = becomes(failed, "failed")
    text = opsai("james", "show", failed)
    check(
        "3 jobs show prints the failed state and its sentence, and none of the reply",
        text.returncode == 0
        and f"{failed} failed" in text.stdout
        and broke["error"]["message"] in text.stdout
        and REPLY_SECRET not in text.stdout + json.dumps(broke),
        (text.returncode, text.stdout, text.stderr),
    )

    listed = opsai("james", "list", "--state", "failed", "--json")
    rows = json.loads(listed.stdout) if listed.returncode == 0 else []
    page = route("failed")
    check(
        "10 jobs list --state failed gives the same rows as the page with that filter",
        [r["id"] for r in rows] == [r["id"] for r in page]
        and rows == page
        and failed in {r["id"] for r in rows}
        and fine not in {r["id"] for r in rows},
        {"exit": listed.returncode, "stderr": listed.stderr[-400:], "cli": rows, "route": page},
    )

    s.refunds.mode = "ok"
    hits = s.refunds.hits
    retried = opsai("james", "retry", failed)
    after = becomes(failed, "done")
    twice = opsai("james", "retry", failed)
    check(
        "4 jobs retry takes the same run to done, and a done job is refused",
        retried.returncode == 0
        and after.get("state") == "done"
        and s.refunds.hits == hits + 1
        and twice.returncode != 0,
        {"retry": (retried.returncode, retried.stderr[-400:]), "job": after, "again": (twice.returncode, twice.stderr)},
    )

    s.refunds.hold()
    hits = s.refunds.hits
    stopped = start(s.api, REFUND["id"], s.people["james"])
    until(lambda: s.refunds.hits > hits, 120)
    cancel = opsai("james", "cancel", stopped)
    s.refunds.release.set()
    cancelled = becomes(stopped, "cancelled")
    check(
        "5 jobs cancel stops a running job, which then offers no try again",
        cancel.returncode == 0 and cancelled.get("state") == "cancelled" and cancelled.get("canRetry") is False,
        {"cancel": (cancel.returncode, cancel.stderr[-400:]), "job": cancelled},
    )

    s.refunds.mode = "fail"
    left = start(s.api, REFUND["id"], s.people["james"])
    becomes(left, "failed")
    s.refunds.mode = "ok"
    publish_workflow(s.api, NOTICE, s.people["other"])
    theirs = start(s.api, NOTICE["id"], s.people["other"])
    until(lambda: shown("other", theirs).get("state") == "done", 120)
    seen = opsai("other", "list")
    show, retry = opsai("other", "show", left), opsai("other", "retry", left)
    check(
        "7 the other team lists none of them, and show and retry are refused",
        theirs in seen.stdout
        and left not in seen.stdout
        and failed not in seen.stdout
        and show.returncode != 0
        and retry.returncode != 0
        and "not found" in (show.stderr + retry.stderr).lower()
        and shown("james", left).get("state") == "failed",
        {"list": seen.stdout, "show": (show.returncode, show.stderr), "retry": (retry.returncode, retry.stderr)},
    )

    every = opsai("admin", "list", "--team", "all", "--page-size", "100", "--json")
    ids = [j["id"] for j in json.loads(every.stdout)] if every.returncode == 0 else []
    refused = opsai("james", "list", "--team", "all")
    check(
        "8 jobs list --team all shows the admin both teams, and is refused to a member",
        {fine, failed, stopped, left, theirs} <= set(ids) and refused.returncode != 0 and not refused.stdout.strip(),
        {"all": ids, "stderr": every.stderr[-400:], "member": (refused.returncode, refused.stderr[-400:])},
    )


with jobs_stack() as stack, tempfile.TemporaryDirectory(prefix="uc-1310-cli-") as tmp:
    steps(stack, profiles(stack.people, Path(tmp)))
finish()
