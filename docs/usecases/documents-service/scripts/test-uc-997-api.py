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

from usecase_harness import ROOT, check, client, data, finish, put_in_files, scratch, until

SCRIPTS = ROOT / "services" / "documents-service" / "scripts"


def reading(extraction: dict[str, Any], type_id: str) -> tuple[str | None, Any]:
    """The type a finished read was made with and the value it holds in that type's `<type>_ref` field."""
    if extraction.get("status") != "done":
        # A read that did not finish says why; the check's message carries it.
        return None, {k: extraction.get(k) for k in ("status", "error", "reason") if extraction.get(k)}
    field = (extraction.get("fields") or {}).get(f"{type_id}_ref") or {}
    return (extraction.get("documentType") or {}).get("id"), field.get("value")


def script(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def held_keys(found: Any) -> list[str]:
    """The field keys of a type's newest version; a type carries its fields under `versions`, none at the top."""
    versions = (found or {}).get("versions") or []
    newest = max(versions, key=lambda v: v.get("version", 0), default={})
    return [f["key"] for f in newest.get("fields") or []]


def make_types(documents: Any, kinds: list[str]) -> dict[str, Any]:
    """Makes the team's type for each kind and says, by kind, why any could not be had.

    A type with the kind's id and no field but `<kind>_ref` is one an earlier run of this script left (a type a team
    made for itself has real fields), so it is deleted and made again: this run then owns the type and the client
    deletes it on the way out. A type the team made for itself stays as it is and is used only when its first field is
    `<kind>_ref`, the one the scripted model's rules read."""
    problems: dict[str, Any] = {}
    for kind in kinds:
        ref = f"{kind}_ref"
        held = documents.get(f"/v1/document-types/{kind}")
        keys = held_keys(data(held)) if held.status_code == 200 else []
        if held.status_code == 200 and keys != [ref]:
            if keys[:1] != [ref]:
                problems[kind] = f"the team's own type holds {keys}, not {ref} first"
            continue
        if held.status_code == 200:
            gone = documents.delete(f"/v1/document-types/{kind}")
            if gone.status_code != 204:
                problems[kind] = f"the type an earlier run left was not deleted: {gone.status_code} {gone.text[:160]}"
                continue
        body = {"id": kind, "name": kind, "fields": [{"key": ref, "type": "text"}]}
        made = documents.post("/v1/document-types", json=body)
        if made.status_code != 201:
            problems[kind] = f"{made.status_code} {made.text[:160]}"
    return problems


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
    rules = script("loan_packet_rules")
    docs = built.truth["documents"]
    # The model's answer for each document, keyed by its first page: its team type id and the value it reads.
    answers = rules.read_answers()
    wanted = [(rules.TEAM_TYPE.get(d["type"], d["type"]), list(range(d["pages"][0], d["pages"][1] + 1))) for d in docs]
    # The first two neighbours of one kind: the second gives its page to the first.
    at = next((i for i in range(len(docs) - 1) if docs[i]["type"] == docs[i + 1]["type"]), None)
    if at is None:
        check("0 the packet holds two neighbouring documents of one kind", False, [d["type"] for d in docs])
        return
    # The scripted model answers this packet from rules generated beside it and committed in script.json; a packet
    # changed without regenerating them reads wrong. This only compares: a run does not write repo files.
    drift = rules.drift()
    check("0 the scripted model's loan packet rules are the ones the packet generates", drift is None, drift)
    with (
        scratch() as run,
        client("files", "builder", run) as files,
        client("documents", "builder", run) as documents,
    ):
        # Files keeps one file per digest and a split belongs to its file, so the same bytes would hand this run the
        # split an earlier run moved pages in. A comment after %%EOF, which readers ignore, gives this run its own.
        packet = built.pdf + f"\n% {run.prefix}\n".encode()
        file_id = put_in_files(files, run.name("loan-packet.pdf"), packet, purpose="case_attachment")
        # The types are made on the target's own team, which a run before this one may have left them in.
        problems = make_types(documents, list(dict.fromkeys(k for k, _ in wanted)))
        check("0 each kind in the packet has a team type the scripted model can read", not problems, problems)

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
        # A read that matched none of the model's rules still has a type and an id; only its value tells them apart.
        wrong = [
            (seg["typeId"], seg["pages"][0], got)
            for seg in first.get("segments") or []
            if seg["typeId"]
            and (got := reading(reads.get(seg["id"]) or {}, seg["typeId"])) != answers.get(seg["pages"][0])
        ]
        check(
            "2 each document is read with its own type's fields",
            bool(reads) and not wrong,
            {"read": len(reads), "wrong": wrong[:3]},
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
        again = data(documents.get(f"/v1/documents/extractions/{now[gaining]}")) if gaining in now else None
        check(
            "4 only the document that gained the page is read again, and every other keeps its reading",
            layout(after) == moved
            and changed == [gaining]
            and reading(again or {}, wanted[at][0]) == answers.get(gaining),
            {"layout": layout(after)[:4], "changed": changed, "again": reading(again or {}, wanted[at][0])},
        )

        listed = documents.get("/v1/documents/splits", params={"fileId": file_id})
        rows = (data(listed) or {}).get("data") or []
        check(
            "5 the file names its split, current and as the move left it",
            [(r["id"], r["current"], r["revision"]) for r in rows] == [(split_id, True, after.get("revision"))]
            and layout(rows[0]) == moved,
            {"status": listed.status_code, "rows": [(r["id"], r["current"], r["revision"]) for r in rows]},
        )

        # Each kind has one field of its own and its documents print one title line, so none differ until a person
        # corrects the value of one of the pay stubs.
        def differing() -> dict[str, Any]:
            return data(documents.get(f"/v1/documents/splits/{split_id}/differences")) or {}

        same = differing()
        stubs = [s for s in after.get("segments") or [] if s["typeId"] == "pay_stub"]
        typed = "Tidewater Marine Holdings"
        fixed = documents.patch(
            f"/v1/documents/extractions/{stubs[-1]['extractionId']}/fields/pay_stub_ref", json={"value": typed}
        )
        found = differing()
        want = [(s["id"], typed if s is stubs[-1] else answers[s["pages"][0]][1]) for s in stubs]
        got = {d["field"]: [(v["segmentId"], v["value"]) for v in d["values"]] for d in found.get("differences") or []}
        check(
            "6 no value differs until one is corrected, and then each document's value is named",
            fixed.status_code == 200
            and same.get("differences") == []
            and same.get("documentsRead") == len(moved)
            and got == {"pay_stub_ref": want},
            {"corrected": fixed.status_code, "before": same, "got": got, "want": want},
        )


main()
finish()
