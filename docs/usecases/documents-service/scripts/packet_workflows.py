# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""What uc-998's api and sdk scripts share: the workflow that splits a packet and starts one child run per notice, the
child that reads one notice by its pages, and the checks on what the children were given and what they read. A script
brings only how it reaches the service (raw HTTP or the Python SDK)."""

from __future__ import annotations

import importlib.util
import sys
import uuid
from collections.abc import Callable
from typing import Any

from usecase_harness import ROOT, check, until

SCRIPTS = ROOT / "services" / "documents-service" / "scripts"
RUN = uuid.uuid4().hex[:8]
CHILD, PARENT = f"uc998_notice_{RUN}", f"uc998_packet_{RUN}"
DONE = ("succeeded", "failed", "cancelled")
# What each notice's run is started with, named as the Start workflow step maps it from the split's document. A notice
# of no type may arrive with `type` null or left out; its confidence is then, with its pages, what flags it.
GIVEN = {"splitId", "fileId", "documentId", "confidence", "pages"}


def script(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def kind_of(type_id: str | None) -> str | None:
    """A split's type for a notice, None for one it could not type: the service answers it as null, the model's own
    word for it is `unknown`, and either is the same flag."""
    return None if type_id in (None, "unknown") else type_id


def layout(split: dict[str, Any]) -> list[tuple[str | None, list[int]]]:
    segments = split.get("segments") or []
    return [(kind_of(s["typeId"]), s["pages"]) for s in sorted(segments, key=lambda s: s["pages"][0])]


def node(id_: str, type_: str, name: str, parameters: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"id": id_, "type": type_, "typeVersion": 1, "name": name, "parameters": parameters or {}}


def wire(a: str, port: str, b: str) -> dict[str, Any]:
    return {"from": {"node": a, "port": port}, "to": {"node": b, "port": "in"}}


# The start form asks for a file, not a file id in a text box, because a step reads `fileId` as a file.
FILE_INPUT = {
    "inputSchema": {
        "type": "object",
        "required": ["fileId"],
        "properties": {"fileId": {"type": "string", "format": "file"}},
    }
}


def notice_workflow() -> dict[str, Any]:
    """Reads the pages of one notice with the type the split found for it; a notice the split gave no type is held for
    a person, not read."""
    read = {
        "file": "$.input.fileId",
        "pages": "$.input.pages",
        "documentType": {"id": "$.input.type", "version": "$.input.version"},
    }
    # Exists, not Equals: it is the one rule that reads a type left out of the input as no type, where a comparison
    # would fail the step for reading a field the run does not have.
    typed = {"conditions": [{"left": "$.input.type", "op": "exists"}]}
    return {
        "schemaVersion": 2,
        "id": CHILD,
        "name": f"Read one notice {RUN}",
        "nodes": [
            node("in", "ops.trigger.request", "Request", FILE_INPUT),
            node("typed", "ops.flow.if", "Has a type", typed),
            node("person", "ops.flow.end", "Held for a person", {"outcome": "held"}),
            node("read", "ops.ai.extract", "Read the notice", read),
            node("read_ok", "ops.flow.end", "Read", {"outcome": "read", "output": "$.nodes.read.out"}),
            node("check", "ops.flow.end", "Needs a look", {"outcome": "needs_check", "output": "$.nodes.read.out"}),
            node("failed", "ops.flow.end", "Not read", {"outcome": "failed"}),
        ],
        "connections": [
            wire("in", "payload", "typed"),
            wire("typed", "true", "read"),
            wire("typed", "false", "person"),
            wire("read", "ok", "read_ok"),
            wire("read", "review", "check"),
            wire("read", "unreadable", "failed"),
            wire("read", "error", "failed"),
        ],
    }


def packet_workflow() -> dict[str, Any]:
    """Splits the packet, then starts the notice workflow once per document the split found, whether or not the
    split was sure of it: a notice a person must look at is still a notice."""
    each = {
        "workflow": CHILD,
        "forEach": "$.nodes.split.out.documents",
        "input": {
            "splitId": "$.nodes.split.out.splitId",
            "fileId": "$.nodes.split.out.fileId",
            "documentId": "$.item.id",
            "type": "$.item.typeId",
            "confidence": "$.item.confidence",
            "pages": "$.item.pages",
        },
    }
    return {
        "schemaVersion": 2,
        "id": PARENT,
        "name": f"Split a packet {RUN}",
        "nodes": [
            node("in", "ops.trigger.request", "Request", FILE_INPUT),
            node("split", "ops.ai.split", "Split the packet", {"file": "$.input.fileId"}),
            node("open", "ops.action.workflow", "Read each notice", each),
            node("started", "ops.flow.end", "Notices started", {"outcome": "started", "output": "$.nodes.split.out"}),
            node("stopped", "ops.flow.end", "Notices not started", {"outcome": "not_started"}),
            node("unsplit", "ops.flow.end", "Packet not split", {"outcome": "split_failed"}),
        ],
        "connections": [
            wire("in", "payload", "split"),
            wire("split", "ok", "open"),
            wire("split", "review", "open"),
            wire("split", "error", "unsplit"),
            wire("open", "started", "started"),
            wire("open", "error", "stopped"),
        ],
    }


def step_of(run: dict[str, Any], node_id: str) -> dict[str, Any]:
    return next((s for s in run.get("steps") or [] if s.get("nodeId") == node_id), {})


def drive(
    start: Callable[[], str],
    get_run: Callable[[str], dict[str, Any]],
    children: Callable[[], list[dict[str, Any]]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Starts the packet workflow and waits for it and for every notice run it started; returns the parent's run and
    each child's run with its steps, by first page."""
    parent_id = start()
    parent = until(lambda: r if (r := get_run(parent_id)).get("status") in DONE else None, timeout=240) or get_run(
        parent_id
    )
    out = step_of(parent, "split").get("output") or {}
    want = len(out.get("documents") or [])

    def ready() -> Any:
        rows = children()
        return rows if len(rows) >= want and all(r.get("status") in DONE for r in rows) else None

    rows = until(ready, timeout=180) or children()
    kids = [get_run(r["id"]) | {"input": r.get("input") or {}} for r in rows]
    return parent, sorted(kids, key=lambda k: (k["input"].get("pages") or [0])[0])


def prove(
    parent: dict[str, Any],
    kids: list[dict[str, Any]],
    wanted: list[tuple[str | None, list[int]]],
    answers: dict[int, tuple[str, str]],
    n: int,
) -> None:
    """Checks `n` and the two after it: the split step's documents, one child run for each with what the split knew of
    it (a notice of no type among them, started and held for a person, not left out), and what each child read from
    its own pages. `answers` is the scripted model's reading of each document by its first page: (type, value)."""
    out = step_of(parent, "split").get("output") or {}
    docs: list[dict[str, Any]] = out.get("documents") or []
    by_id = {d["id"]: d for d in docs}
    given = [k["input"] for k in kids]
    check(
        f"{n} a workflow's Split step finds the packet's notices and the run ends having started them",
        parent.get("status") == "succeeded"
        and parent.get("outcome") == "started"
        and [(kind_of(d["typeId"]), d["pages"]) for d in sorted(docs, key=lambda d: d["pages"][0])] == wanted,
        {
            "status": parent.get("status"),
            "outcome": parent.get("outcome"),
            "error": parent.get("error"),
            "got": docs[:4],
        },
    )
    unsure = [d for d in docs if kind_of(d["typeId"]) is None or d["confidence"] == "low"]
    check(
        f"{n + 1} one run starts for each notice, one the split has no type for included and flagged by its confidence "
        "and its empty type, each given its split, document, type, confidence and pages",
        len(kids) == len(docs) == len(wanted)
        and bool(unsure)
        and {g.get("documentId") for g in given} == set(by_id)
        and all(
            set(g) >= GIVEN and g["splitId"] == out.get("splitId") and g["fileId"] == out.get("fileId") for g in given
        )
        and all(
            (kind_of(g.get("type")), g["confidence"], g["pages"])
            == (kind_of((d := by_id.get(g["documentId"], {})).get("typeId")), d.get("confidence"), d.get("pages"))
            for g in given
        ),
        {"children": len(kids), "documents": len(docs), "want": len(wanted), "unsure": unsure[:2], "given": given[-2:]},
    )
    wrong: list[Any] = []
    for kid, g in zip(kids, given, strict=False):
        kind = kind_of(g.get("type"))
        if kind is None:
            # Held for a person: it must not have been read, and no read of it may stand in for one.
            if step_of(kid, "read"):
                wrong.append(("untyped notice was read", g.get("pages"), kid.get("status")))
            continue
        said = step_of(kid, "read").get("output") or {}
        got = ((said.get("fields") or {}).get(f"{kind}_ref") or {}).get("value")
        if (
            kid.get("status") != "succeeded"
            or said.get("pagesRead") != g.get("pages")
            or got != answers.get(g["pages"][0], ("", ""))[1]
        ):
            wrong.append((kind, g.get("pages"), kid.get("status"), said.get("pagesRead"), got))
    check(
        f"{n + 2} each typed notice's run reads its own pages and gets its own type's field, not a neighbour's, and "
        "the untyped one is held for a person, not read",
        bool(kids) and not wrong,
        {"wrong": wrong[:3]},
    )
