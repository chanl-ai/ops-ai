"""`opsai runs` and `opsai tasks`: workflow runs as the Runs page shows them (start, status, events as they happen,
cancel, retry, redrive, bulk), and Human Tasks as the Human Tasks queue shows them (list, open one, decide it)."""

from __future__ import annotations

import argparse
import getpass
import sys
from typing import Any

from ops_ai import Forbidden, OpsAI, OpsError

from .common import client, emit, parser, payload, refuse, short, table, verb_options


def runs_main(argv: list[str]) -> int:
    ap = parser("opsai runs", "Start and follow workflow runs.")
    sub = ap.add_subparsers(dest="verb", required=True)
    common = [verb_options()]
    listing = sub.add_parser("list", parents=common, help="runs, newest first")
    listing.add_argument("--workflow")
    listing.add_argument("--status", action="append")
    start = sub.add_parser("start", parents=common, help="start a run of a workflow's current version; test by default")
    start.add_argument("workflow")
    start.add_argument("--input", help="the input: k=v,k=v, JSON, a file, or - for standard input")
    start.add_argument("--live", action="store_true", help="a live run, which reaches real systems")
    start.add_argument("--wait", action="store_true", help="wait until it ends or stops at a Human Task")
    for name, text in (
        ("show", "a run's status"),
        ("events", "a run's events as they happen, until it ends or waits"),
        ("cancel", "cancel a run"),
        ("retry", "queue a Stuck run again from its last step"),
        ("redrive", "queue a Failed or Stuck run again from its failed step"),
    ):
        sub.add_parser(name, parents=common, help=text).add_argument("run")
    bulk = sub.add_parser("bulk", parents=common, help="redrive or cancel every run a filter matches")
    bulk.add_argument("action", choices=("redrive", "cancel"))
    bulk.add_argument("--workflow")
    bulk.add_argument("--kind", help="the error kind: input, refused, upstream, timeout or internal")
    bulk.add_argument("--code", help="the error code, as a run's failure shows it")
    bulk.add_argument("--from", dest="created_from", help="runs started at or after this ISO time")
    bulk.add_argument("--to", dest="created_to", help="runs started before this ISO time")
    ns = ap.parse_args(argv)
    try:
        return _runs(ns, client(ns))
    except Exception as exc:
        return refuse(exc)


def _runs(ns: argparse.Namespace, ops: OpsAI) -> int:
    if ns.verb == "list":
        found = ops.runs.list(workflow_id=ns.workflow, status=ns.status)
        return table(ns, found, "id", "workflowId", "mode", "status", "outcome", "createdAt")
    if ns.verb == "start":
        started = ops.runs.start(ns.workflow, input=payload(ns.input), mode="live" if ns.live else "test")
        if ns.wait:
            done = ops.runs.wait(str(started["runId"]), check=True)
            return emit(ns, done, text=_status(done))
        return emit(ns, started, text=f"{started.get('runId')} started")
    if ns.verb == "show":
        run = ops.runs.get(ns.run)
        return emit(ns, run, text=_status(run))
    if ns.verb == "events":
        seen = []
        for event in ops.runs.stream(ns.run):
            e = event.get("data") if isinstance(event.get("data"), dict) else event
            seen.append(e)
            if not ns.as_json and not ns.quiet:
                sys.stdout.write(event_line(e) + "\n")
                sys.stdout.flush()
        return emit(ns, seen) if ns.as_json else 0
    if ns.verb == "cancel":
        return emit(ns, ops.runs.cancel(ns.run))
    if ns.verb == "retry":
        return emit(ns, ops.runs.retry(ns.run))
    if ns.verb == "redrive":
        return emit(ns, ops.runs.redrive(ns.run))
    if ns.verb == "bulk":
        given = {
            "workflowId": ns.workflow,
            "kind": ns.kind,
            "code": ns.code,
            "createdFrom": ns.created_from,
            "createdTo": ns.created_to,
        }
        done = ops.runs.bulk(ns.action, **{k: v for k, v in given.items() if v is not None})
        return emit(ns, done, text=f"{len(done['changed'])} changed, {len(done['skipped'])} skipped")
    return 2


def event_line(e: dict[str, Any]) -> str:
    """One run event as the run page's timeline shows it: when, what, which step, and the step's detail."""
    detail = dict(e.get("data") or {})
    phase = detail.pop("phase", "")
    rest = short(detail, 120) if detail else ""
    return " ".join(str(p) for p in (e.get("seq"), e.get("at"), e.get("type"), e.get("node") or "", phase, rest) if p)


def _status(run: dict[str, Any]) -> str:
    task = f" task {run['taskId']}" if run.get("taskId") else ""
    return f"{run.get('id')} {run.get('status')} {run.get('outcome') or ''}{task}".strip()


def tasks_main(argv: list[str]) -> int:
    ap = parser("opsai tasks", "Human Tasks: list, open, decide.")
    sub = ap.add_subparsers(dest="verb", required=True)
    common = [verb_options()]
    listing = sub.add_parser("list", parents=common, help="the Human Tasks queue")
    listing.add_argument("--view", help="the queue's tab, e.g. mine, open, done")
    listing.add_argument("--search")
    types = sub.add_parser("types", parents=common, help="the task types a team defines")
    types.add_argument("--search")
    sub.add_parser("show", parents=common, help="one task").add_argument("task")
    decide = sub.add_parser("decide", parents=common, help="send one of the actions the task offers")
    decide.add_argument("task")
    decide.add_argument("decision", help="the action, e.g. approve or reject")
    decide.add_argument("--reason")
    decide.add_argument("--fields", help="the task's form fields: k=v,k=v, JSON, a file, or -")
    approve = sub.add_parser("approve", parents=common, help="approve a task, such as a write a chat held")
    approve.add_argument("task")
    approve.add_argument("--reason")
    approve.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the approver's password once from standard input, instead of asking when the write asks for it",
    )
    ns = ap.parse_args(argv)
    try:
        return _tasks(ns, client(ns))
    except Exception as exc:
        return refuse(exc)


def _tasks(ns: argparse.Namespace, ops: OpsAI) -> int:
    if ns.verb == "list":
        found = ops.tasks.list(view=ns.view, search=ns.search)
        return table(ns, found, "id", "kind", "title", "risk", "status")
    if ns.verb == "types":
        return table(ns, ops.task_types.list(search=ns.search), "id", "name", "description")
    if ns.verb == "show":
        return emit(ns, ops.tasks.get(ns.task))
    if ns.verb == "decide":
        fields = payload(ns.fields) if ns.fields else {}
        inputs = {"inputs": fields} if fields else {}
        return emit(ns, ops.tasks.decide(ns.task, ns.decision, reason=ns.reason, **inputs))
    if ns.verb == "approve":
        # A password on the command line or in the environment would sit in shell history and process lists, and a
        # standing one would confirm every step-up without the approver being asked: it is read from standard input
        # on request, and otherwise asked for, without echo, each time the write asks to confirm it is them.
        # Read once, so the calls before and after the password prompt name the same approval.
        # Someone who may decide a task may not be let read it: the decision is then sent with no name.
        try:
            held = (ops.tasks.get(ns.task) or {}).get("approvalId")
        except Forbidden:
            held = None
        if ns.password_stdin:
            return emit(
                ns,
                ops.tasks.approve(
                    ns.task, password=sys.stdin.readline().rstrip("\n"), reason=ns.reason, approval_id=held
                ),
            )
        try:
            return emit(ns, ops.tasks.approve(ns.task, reason=ns.reason, approval_id=held))
        except OpsError as exc:
            if exc.code != "step_up_required":
                raise
        password = getpass.getpass("Confirm it is you. Password: ")
        return emit(ns, ops.tasks.approve(ns.task, password=password, reason=ns.reason, approval_id=held))
    return 2
