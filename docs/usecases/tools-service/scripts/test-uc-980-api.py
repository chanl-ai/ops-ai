"""uc-980, api layer: docs/usecases/tools-service/tools-outcomes-on-staging.md, job 1. A builder looking for a tool
describes the job, not the tool's name, and the directory finds the tool whose description does that job. Runs on
the staging app only, as the roles team's builder; it writes nothing. No model call."""

from __future__ import annotations

from on_staging import rows
from usecase_harness import check, client, finish, scratch

# Each search is how a person says the job; the tool's own description says the same thing in other words.
JOBS = {
    "balance": "get_account",
    "how much money is in an account": "get_account",
    "freeze money on an account": "place_hold",
    "look up a customer by email": "search_customers",
}

with scratch() as run, client("agents", "builder", run) as tools:
    for words, tool in JOBS.items():
        found = tools.get("/v1/tools", params={"search": words, "pageSize": 50})
        names = [t.get("name") for t in rows(found)]
        check(f"searching '{words}' lists {tool}", tool in names, names[:8] or found.text[:200])

finish()
