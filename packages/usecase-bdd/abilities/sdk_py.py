"""The sdk layer for the Python SDK: each command is one step of a use case, made with the SDK's typed calls.

Run as `python -I sdk_py.py <command>` with the JSON arguments on standard input and each person's password in
UC_PW_<PERSONA> (bridge.mjs); prints one JSON line. The steps keep no state here: what one
command returns (run, read, workflow ids) the next one is given back.
"""

import contextlib
import importlib.util
import json
import os
import sys
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))

from ops_ai import OpsAI  # noqa: E402

NONE: dict[str, Any] = {}
NOTICE = ROOT / "services/agents-service/tests/fixtures/mailbox/levy_notice_smudged.pdf"


def person(a: dict[str, Any], who: str) -> Any:
    """`who` is the story's persona; the target names the person and the services (abilities/target.ts). The
    password comes from the environment (UC_PW_<PERSONA>, set by bridge.mjs), never from the arguments."""
    p = a["people"][who]
    password = os.environ[f"UC_PW_{who.upper()}"]
    return OpsAI.sign_in(p["email"], password, base_url=a["console"], services=a["services"], team=p["team"])


def staging_people(a: dict[str, Any]) -> dict[str, Any]:
    """Each persona's staging role account in roles team 1, from staging-roles.env by deploy/fly/role_accounts.py.
    The addresses and passwords go back to the runner's process only; nothing prints them."""
    spec = importlib.util.spec_from_file_location("role_accounts", ROOT / "deploy/fly/role_accounts.py")
    assert spec and spec.loader
    accounts = importlib.util.module_from_spec(spec)
    sys.modules["role_accounts"] = accounts  # its dataclasses look their module up by name
    spec.loader.exec_module(accounts)
    values = accounts.read_env(accounts.roles_file())
    people: dict[str, Any] = {}
    for persona, role in a["roles"].items():
        who = accounts.deployed_account(values, role, 1)
        if who is None:
            raise SystemExit(f"no staging account for {role}; fix: {accounts.SEED_FIX}")
        people[persona] = {"email": who.email, "password": who.password, "team": who.team}
    return people


def seeded_type(name: str) -> dict[str, Any]:
    spec = importlib.util.spec_from_file_location(
        "seed", ROOT / "services/documents-service/scripts/seed_document_types.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return dict(getattr(mod, name))


def checked_copy(source: dict[str, Any], workflow_id: str, type_id: str) -> dict[str, Any]:
    """The mailed-document workflow cut to read, check, save the typed values and open the cases, with every read
    sent to the check whatever the reader's confidence."""
    keep = {"start", "read", "save_for_check", "check", "save_typed", "open", "manual", "not_opened"}
    nodes = [n for n in source["nodes"] if n["id"] in keep]
    for n in nodes:
        if n["id"] == "start":
            n["parameters"].pop("onlyFromWorkflows", None)
        if n["id"] == "read":
            n["parameters"]["documentType"] = {"id": type_id, "version": 1}
    nodes.append(
        {
            "id": "done",
            "type": "ops.flow.end",
            "typeVersion": 1,
            "name": "Cases opened",
            "parameters": {"outcome": "cases_opened"},
        }
    )
    links = [
        c
        for c in source["connections"]
        if c["from"]["node"] in keep
        and c["to"]["node"] in keep
        and not (c["from"]["node"] == "read" and c["from"]["port"] == "ok")
    ]
    links += [
        {"from": {"node": "read", "port": "ok"}, "to": {"node": "save_for_check", "port": "in"}},
        {"from": {"node": "open", "port": "started"}, "to": {"node": "done", "port": "in"}},
    ]
    return {
        "schemaVersion": 2,
        "id": workflow_id,
        "name": f"{workflow_id} mailed document, always checked",
        "description": "A use case's own copy; removed when the use case ends.",
        "nodes": nodes,
        "connections": links,
    }


def publish_copy(a: dict[str, Any]) -> dict[str, Any]:
    james = person(a, "James")
    type_id, workflow_id = f"{a['prefix']}_legal_notice", f"{a['prefix']}_mail_document"
    james.raw.documents.document_types_create(
        {**seeded_type("LEGAL_NOTICE"), "id": type_id, "name": f"{a['prefix']} Legal notice"}
    )
    source = james.workflows.get_definition("mail_document")["definition"]
    james.workflows.apply(checked_copy(source, workflow_id, type_id))
    james.workflows.publish(workflow_id)
    return {"workflowId": workflow_id, "typeId": type_id, "stage": james.workflows.get_definition(workflow_id)["stage"]}


def send_notice(a: dict[str, Any]) -> dict[str, Any]:
    james = person(a, "James")
    up = james.upload(
        f"{a['prefix']} levy notice.pdf", NOTICE.read_bytes(), mime="application/pdf", purpose="case_attachment"
    )
    run = james.runs.start(
        a["workflowId"],
        input={"fileId": up["id"], "name": f"{a['prefix']} levy notice.pdf", "from": "registry@court.example"},
    )
    waited = james.runs.wait(run["runId"], timeout=180)
    read = next(s["output"] for s in waited["steps"] if isinstance(s.get("output"), dict) and "records" in s["output"])
    return {"runId": run["runId"], "status": waited["status"], "fileId": up["id"], "extractionId": read["extractionId"]}


def correct_and_approve(a: dict[str, Any]) -> dict[str, Any]:
    maya = person(a, "Maya")
    # The review shows the person deciding it the real values, as its screen does; the extraction's own read masks
    # personal data, and a mask cannot be typed back.
    read = maya.raw.agents.tasks_get_review(a["runId"])["read"]
    edited = [
        {"values": {**r["values"], **({a["field"]: a["value"]} if i == 0 else {})}}
        for i, r in enumerate(read["records"])
    ]
    decided = maya.tasks.decide(a["runId"], "approve", inputs={"edited": edited})
    return {"decided": decided.get("status"), "edited": edited[0]["values"]}


def facts(a: dict[str, Any]) -> dict[str, Any]:
    """What the Then lines check, read for this run only: the read, its corrections and the cases it opened."""
    maya = person(a, "Maya")
    run = maya.raw.agents.runs_get_engine(a["runId"])
    # A decided run is queued, then running, before its save step writes; runs.wait would also stop at "waiting".
    for _ in range(90):
        if not a.get("settle") or run["status"] not in ("waiting", "running", "queued"):
            break
        time.sleep(1)
        run = maya.raw.agents.runs_get_engine(a["runId"])
    else:
        raise TimeoutError(f"run {a['runId']} is still {run['status']} after 90 s")
    read = maya.raw.documents.documents_get_extraction(a["extractionId"])
    opened: dict[str, Any] = next(
        (s["output"] for s in run["steps"] if isinstance(s.get("output"), dict) and "runs" in s["output"]), NONE
    )
    cases = [
        {**maya.raw.agents.runs_get_engine(r["runId"])["input"].get("record", {}), "runId": r["runId"]}
        for r in opened.get("runs", [])
    ]
    errors = [s["output"] for s in run["steps"] if isinstance(s.get("output"), dict) and "error" in s["output"]]
    return {
        "run": run["status"],
        "outcome": run.get("outcome"),
        "values": read["records"][0]["values"],
        "corrections": read.get("corrections") or [],
        "cases": cases,
        "errors": errors,
    }


def teardown(a: dict[str, Any]) -> dict[str, Any]:
    james = person(a, "James")
    left: list[str] = []
    for rid in a.get("runIds", []):
        with contextlib.suppress(Exception):  # best effort; what stays is counted below
            james.runs.cancel(rid)
        if james.raw.agents.runs_get_engine(rid)["status"] in ("waiting", "running", "queued"):
            left.append(rid)
    workflow_ids: list[str] = a.get("workflowIds") or []
    for wid in workflow_ids:
        with contextlib.suppress(Exception):  # best effort; what stays is counted below
            james.workflows.archive(wid)
        try:
            if not james.workflows.get_definition(wid).get("archivedAt"):
                left.append(wid)
        except Exception as exc:
            if "not_found" not in str(exc):
                raise
    # Files go before the type, since a type in use by a file's read may refuse to go. Each is read back after.
    file_ids: list[str] = a.get("fileIds") or []
    for fid in file_ids:
        with contextlib.suppress(Exception):  # best effort; what stays is counted below
            james.raw.files.files_delete(fid)
        if still_there(partial(james.raw.files.files_get, fid)):
            left.append(f"file {fid}")
    if a.get("typeId"):
        with contextlib.suppress(Exception):  # best effort; what stays is counted below
            james.raw.documents.document_types_delete(a["typeId"])
        if still_there(partial(james.raw.documents.document_types_get, a["typeId"])):
            left.append(f"document type {a['typeId']}")
    return {"leftBehind": left}


def still_there(read: Callable[[], Any]) -> bool:
    """True when the record still answers a read; a not-found answer means it is gone."""
    try:
        read()
    except Exception as exc:
        if "not_found" in str(exc) or "404" in str(exc):
            return False
        raise
    return True


# ---- the sanity stories' phrases, one SDK call each ----------------------------------------------------------------


def me(a: dict[str, Any]) -> dict[str, Any]:
    got = person(a, a["who"]).raw.platform.me_get()
    return {"email": got["user"]["email"], "teams": [t["id"] for t in got["teams"]]}


def knowledge_bases(a: dict[str, Any]) -> list[str]:
    return [b["name"] for b in person(a, a["who"]).knowledge.list()]


def apps(a: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"name": c.get("name"), "state": c.get("appState")} for c in person(a, a["who"]).apps.list()]


def upload_text(a: dict[str, Any]) -> dict[str, Any]:
    return person(a, a["who"]).upload(a["name"], a["text"].encode(), mime="text/plain", purpose="case_attachment")


def files_named(a: dict[str, Any]) -> list[dict[str, Any]]:
    return [f for f in person(a, a["who"]).files.list() if f.get("name") == a["name"]]


def publish_definition(a: dict[str, Any]) -> dict[str, Any]:
    ops = person(a, a["who"])
    ops.workflows.apply(a["definition"])
    ops.workflows.publish(a["definition"]["id"])
    return {"stage": ops.workflows.get_definition(a["definition"]["id"])["stage"]}


def start_run(a: dict[str, Any]) -> dict[str, Any]:
    ops = person(a, a["who"])
    run = ops.runs.start(a["workflowId"], input={})
    return ops.runs.wait(run["runId"], timeout=120)


def decide(a: dict[str, Any]) -> dict[str, Any]:
    ops = person(a, a["who"])
    ops.tasks.decide(a["taskId"], a["decision"])
    return ops.runs.wait(a["runId"], timeout=120)


def task(a: dict[str, Any]) -> dict[str, Any]:
    return person(a, a["who"]).tasks.get(a["taskId"])


COMMANDS: dict[str, Callable[[dict[str, Any]], Any]] = {
    "me": me,
    "knowledge_bases": knowledge_bases,
    "apps": apps,
    "upload_text": upload_text,
    "files_named": files_named,
    "publish_definition": publish_definition,
    "start_run": start_run,
    "decide": decide,
    "task": task,
    "staging_people": staging_people,
    "seed_type": lambda a: seeded_type(a["name"]),
    "publish_copy": publish_copy,
    "send_notice": send_notice,
    "correct_and_approve": correct_and_approve,
    "facts": facts,
    "teardown": teardown,
}

if __name__ == "__main__":
    try:
        sys.stdout.write(json.dumps(COMMANDS[sys.argv[1]](json.loads(sys.stdin.read())), default=str) + "\n")
    except Exception as exc:
        sys.stdout.write(json.dumps({"error": f"{type(exc).__name__}: {exc}"}) + "\n")
