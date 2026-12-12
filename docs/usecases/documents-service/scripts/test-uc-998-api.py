# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-998 one notice of a packet is read apart from its neighbours, api layer:
docs/usecases/documents-service/one-notice-of-a-packet-is.md. The documents service on the target, whose scripted
model answers each document of the generated loan packet with its type's field (the demo fake OpenAI's loan packet
rules), so this proves which pages reach the model and what the route says about a page the file lacks, not the
model's accuracy."""

from __future__ import annotations

import importlib.util
import sys
from typing import Any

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


def split_done(documents: Any, split_id: str) -> dict[str, Any]:
    """The split once it is done, waited for in the background."""

    def ready() -> Any:
        found = data(documents.get(f"/v1/documents/splits/{split_id}")) or {}
        return found if found.get("status") in ("done", "failed") else None

    return until(ready, timeout=90) or {}


def settled(documents: Any, asked: Any) -> dict[str, Any]:
    """A read once it ends: a file of many pages is answered 202 and read in the background."""
    found = data(asked) or {}
    if asked.status_code != 202:
        return found

    def ready() -> Any:
        row = data(documents.get(f"/v1/documents/extractions/{found['id']}")) or {}
        return row if row.get("status") in ("done", "failed") else None

    return until(ready, timeout=90) or found


def main() -> None:
    built = script("make_loan_packet").build(small=True)
    rules = script("loan_packet_rules")
    docs = built.truth["documents"]
    answers = rules.read_answers()
    wanted = [(rules.TEAM_TYPE.get(d["type"], d["type"]), list(range(d["pages"][0], d["pages"][1] + 1))) for d in docs]
    total = docs[-1]["pages"][1]
    # A notice with a neighbour on each side and more than one page: the pages a mistaken read would pick up are
    # the ones either side of it.
    at = next((i for i in range(1, len(docs) - 1) if len(wanted[i][1]) > 1), None)
    if at is None:
        check("0 the packet holds a document of several pages between two others", False, [d["type"] for d in docs])
        return
    drift = rules.drift()
    check("0 the scripted model's loan packet rules are the ones the packet generates", drift is None, drift)
    kind, pages = wanted[at]
    with (
        scratch() as run,
        client("files", "builder", run) as files,
        client("documents", "builder", run) as documents,
    ):
        file_id = put_in_files(files, run.name("loan-packet.pdf"), built.pdf, purpose="case_attachment")
        for each in dict.fromkeys(k for k, _ in wanted):
            field = {"key": f"{each}_ref", "type": "text"}
            made = documents.post("/v1/document-types", json={"id": each, "name": each, "fields": [field]})
            if made.status_code not in (201, 409):
                check(f"0 the team type {each} is made", False, made.text[:200])

        asked = documents.post("/v1/documents/splits", json={"fileId": file_id})
        found = split_done(documents, data(asked)["id"]) if asked.status_code == 202 else {}
        check(
            "1 the packet is split into the notices it holds, each with its pages",
            asked.status_code == 202 and layout(found) == wanted,
            {"status": asked.status_code, "got": layout(found)[:4], "want": wanted[:4]},
        )

        # What a workflow does with a split: the segment's pages go to the extraction as they are.
        segment = next((s for s in found.get("segments") or [] if s["pages"][0] == pages[0]), {})
        notice = settled(
            documents,
            documents.post(
                "/v1/documents/extractions",
                json={"fileId": file_id, "documentTypeId": kind, "pages": segment.get("pages", pages)},
            ),
        )
        field = (notice.get("fields") or {}).get(f"{kind}_ref") or {}
        check(
            "2 one notice is read from its own pages and the reply names them",
            notice.get("status") == "done"
            and notice.get("pagesRead") == pages
            and notice.get("readPages") == len(pages)
            and field.get("value") == answers.get(pages[0]),
            {
                "status": notice.get("status"),
                "error": notice.get("error"),
                "pagesRead": notice.get("pagesRead"),
                "readPages": notice.get("readPages"),
                "value": field.get("value"),
                "want": (pages, answers.get(pages[0])),
            },
        )

        past = documents.post(
            "/v1/documents/extractions",
            json={"fileId": file_id, "documentTypeId": kind, "pages": [pages[0], total + 1]},
        )
        refused = settled(documents, past) if past.status_code == 202 else {}
        says = (past.json().get("error") or {}) if past.status_code == 400 else (refused.get("error") or {})
        check(
            "3 a page the packet does not have is refused with its own code",
            (past.status_code == 400 or refused.get("status") == "failed")
            and says.get("code") == "page_out_of_range"
            and str(total + 1) in says.get("message", "")
            and f"{total} pages" in says.get("message", ""),
            {"status": past.status_code, "error": says, "pages": total},
        )


main()
finish()
