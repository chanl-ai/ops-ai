"""`opsai jobs`: background jobs as the Jobs page shows them (list, show, retry, cancel)."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from ops_ai import OpsAI
from ops_ai.errors import EXIT_CODES, Conflict

from .common import client, emit, parser, refuse, table, verb_options

# `--team all` asks for every team's jobs. It is a filter of the list, never a team to act in.
ALL_TEAMS = "all"


def main(argv: list[str]) -> int:
    ap = parser("opsai jobs", "See background jobs, try a failed one again or stop one.")
    sub = ap.add_subparsers(dest="verb", required=True)
    common = [verb_options()]
    listing = sub.add_parser("list", parents=common, help="jobs, newest first; --team all for every team's")
    listing.add_argument("--state", action="append", help="waiting, running, done, failed, stuck or cancelled")
    listing.add_argument("--kind", action="append", help="the kind of job, e.g. workflow_run")
    listing.add_argument("--since", help="finished jobs from this ISO time; the last 30 days when left out")
    listing.add_argument("--search")
    listing.add_argument("--page", type=int)
    listing.add_argument("--page-size", type=int)
    for name, text in (
        ("show", "one job"),
        ("retry", "try a failed or stuck job again"),
        ("cancel", "stop a job that has not ended"),
    ):
        sub.add_parser(name, parents=common, help=text).add_argument("job")
    ns = ap.parse_args(argv)
    every_team = ns.team == ALL_TEAMS
    if every_team:
        ns.team = None
    try:
        return _jobs(ns, client(ns), every_team)
    except Exception as exc:
        # A 409 here is the job's state not allowing the verb: a refusal, whatever kind its code carries.
        return refuse(exc, refused=EXIT_CODES["refused"] if isinstance(exc, Conflict) else None)


def _jobs(ns: argparse.Namespace, ops: OpsAI, every_team: bool) -> int:
    if ns.verb == "list":
        found = ops.jobs.list(
            state=ns.state,
            kind=ns.kind,
            team=ALL_TEAMS if every_team else None,
            since=ns.since,
            search=ns.search,
            page=ns.page,
            page_size=ns.page_size,
        )
        done = table(ns, found["data"], "id", "state", "kind", "subject.name", "teamName", "queuedAt")
        # Both notes go to stderr, so the rows on stdout stay what a script reads.
        if found["unreachable"]:
            sys.stderr.write(f"{', '.join(found['unreachable'])} could not be reached; their jobs are not listed\n")
        pages = found["pagination"]
        if pages["hasNext"]:
            sys.stderr.write(f"{pages['total']} jobs in all; --page {pages['page'] + 1} shows the next\n")
        return done
    if ns.verb == "show":
        job = ops.jobs.get(ns.job)
    elif ns.verb == "retry":
        job = ops.jobs.retry(ns.job)
    else:
        job = ops.jobs.cancel(ns.job)
    return emit(ns, job, text=_status(job))


def _status(job: dict[str, Any]) -> str:
    line = f"{job['id']} {job['state']} {job['kind']} {job['subject']['name']}"
    error = job.get("error")
    return f"{line}\n{error['code']}: {error['message']}" if error else line
