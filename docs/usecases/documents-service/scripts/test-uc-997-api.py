# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-997 a loan packet is split into its documents and a moved page reads only what changed, api layer:
docs/usecases/documents-service/split-a-loan-packet-and-move.md. The documents service on the target, whose
scripted model answers the split with the generated packet's ground truth and each read with its type's field (the
demo fake OpenAI's loan packet rules), so this proves what happens around the model, not the model's accuracy."""

from __future__ import annotations

import importlib.util
import sys
from typing import Any

from loan_packet_rules import TEAM_TYPE, drift
from usecase_harness import ROOT, check, client, data, finish, put_in_files, scratch, until

SCRIPTS = ROOT / "services" / "documents-service" / "scripts"


def script(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def layout(split: dict[str, Any]) -> list[tuple[str | None, list[int]]]:
    segments = split.get("segments") or []
    return [(s["typeId"], s["pages"]) for s in sorted(segments, key=lambda s: s["pages"][0])]


def finished(documents: Any, split_id: str, replaced: tuple[int, str | None] | None = None) -> dict[str, Any]:
    """The split once it is done and every typed segment is read, waited for in the background.

    After a move the old reads keep their extraction id until the new ones finish, so `replaced` names the segment
    (by first page) and the id it held: the wait ends only when that segment holds another one."""

    def ready() -> Any:
        found = data(documents.get(f"/v1/documents/splits/{split_id}")) or {}
        typed = [s for s in found.get("segments") or [] if s["typeId"]]
        if replaced:
            page, old = replaced
            new = next((s["extractionId"] for s in found.get("segments") or [] if s["pages"][0] == page), None)
            if new in (None, old):
                return None
        return found if found.get("status") == "done" and typed and all(s["extractionId"] for s in typed) else None

    return until(ready, timeout=90) or data(documents.get(f"/v1/documents/splits/{split_id}")) or {}


def main() -> None:
    built = script("make_loan_packet").build(small=True)
    docs = built.truth["documents"]
    wanted = [(TEAM_TYPE.get(d["type"], d["type"]), list(range(d["pages"][0], d["pages"][1] + 1))) for d in docs]
    # The first two neighbours of one kind: the second gives its page to the first.
    at = next((i for i in range(len(docs) - 1) if docs[i]["type"] == docs[i + 1]["type"]), None)
    if at is None:
        check("0 the packet holds two neighbouring documents of one kind", False, [d["type"] for d in docs])
        return
    # The scripted model answers this packet from rules generated beside it; a packet changed without them reads wrong.
    check("0 the scripted model's loan packet rules are the ones the packet generates", drift() is None, drift())
    with (
        scratch() as run,
        client("files", "builder", run) as files,
        client("documents", "builder", run) as documents,
    ):
        file_id = put_in_files(files, run.name("loan-packet.pdf"), built.pdf, purpose="case_attachment")
        for kind in dict.fromkeys(k for k, _ in wanted):
            field = {"key": f"{kind}_ref", "type": "text"}
            made = documents.post("/v1/document-types", json={"id": kind, "name": kind, "fields": [field]})
            if made.status_code == 201:
                continue
            # A type the team already holds is the one the scripted model reads only when it has the `<kind>_ref` field.
            held = documents.get(f"/v1/document-types/{kind}") if made.status_code == 409 else made
            keys = [f["key"] for f in (data(held) or {}).get("fields", [])] if held.status_code == 200 else []
            if f"{kind}_ref" not in keys:
                check(f"0 the team type {kind} is made", False, made.text[:200])

        asked = documents.post("/v1/documents/splits", json={"fileId": file_id})
        split_id = data(asked)["id"] if asked.status_code == 202 else ""
        first = finished(documents, split_id) if split_id else {}
        check(
            "1 the packet is split into the documents it holds, with the pages and type of each",
            asked.status_code == 202 and layout(first) == wanted,
            {"status": asked.status_code, "body": asked.text[:200], "got": layout(first)[:4], "want": wanted[:4]},
        )

        reads: dict[str, dict[str, Any]] = {}
        for seg in first.get("segments") or []:
            if seg.get("extractionId"):
                reads[seg["id"]] = data(documents.get(f"/v1/documents/extractions/{seg['extractionId']}")) or {}
        wrong = [
            (seg["typeId"], (reads.get(seg["id"]) or {}).get("documentType", {}).get("id"))
            for seg in first.get("segments") or []
            if seg["typeId"] and (reads.get(seg["id"]) or {}).get("documentType", {}).get("id") != seg["typeId"]
        ]
        check(
            "2 each document is read with its own type's fields",
            bool(reads) and not wrong,
            {"read": len(reads), "wrong": wrong[:5]},
        )

        before = {s["pages"][0]: s["extractionId"] for s in first.get("segments") or []}
        moved = [*wanted]
        moved[at : at + 2] = [(wanted[at][0], wanted[at][1] + wanted[at + 1][1])]
        body = {"revision": first.get("revision"), "segments": [{"typeId": k, "pages": p} for k, p in moved]}
        put = documents.put(f"/v1/documents/splits/{split_id}/segments", json=body)
        check("3 moving a page into the neighbouring document is accepted", put.status_code == 200, put.text[:300])

        gaining = docs[at]["pages"][0]
        after = finished(documents, split_id, (gaining, before.get(gaining))) if put.status_code == 200 else {}
        now = {s["pages"][0]: s["extractionId"] for s in after.get("segments") or []}
        changed = sorted(p for p, e in now.items() if before.get(p) != e)
        check(
            "4 only the document that gained the page is read again, and every other keeps its reading",
            layout(after) == moved and changed == [docs[at]["pages"][0]],
            {"layout": layout(after)[:4], "changed": changed},
        )


main()
finish()
