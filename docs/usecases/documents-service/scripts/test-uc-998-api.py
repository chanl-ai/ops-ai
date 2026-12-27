# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-998 a workflow splits a packet into its notices and reads each one apart, api layer:
docs/usecases/documents-service/one-notice-of-a-packet-is.md. On the target stack (its worker, its scripted model whose
loan packet rules answer each document of the generated packet with its type's field): steps 1 to 3 call
documents-service for the split, one notice's pages and a page the packet lacks; steps 4 to 7 publish and run a
workflow of a Split step and a Start workflow step, then check each notice's run. The packet ends with a routing sheet
the split cannot type: no team type is made for it, its run still starts, and what it is given flags it. It proves
which pages reach the model and what each run is given, not the model's accuracy."""

from __future__ import annotations

from typing import Any

import packet_workflows as pw
from usecase_harness import check, client, data, every_page, finish, put_in_files, scratch, target_team, until


def settled(documents: Any, asked: Any) -> dict[str, Any]:
    """A read once it ends: a file of many pages is answered 202 and read in the background."""
    found = data(asked) or {}
    if asked.status_code != 202:
        return found

    def ready() -> Any:
        row = data(documents.get(f"/v1/documents/extractions/{found['id']}")) or {}
        return row if row.get("status") in ("done", "failed") else None

    return until(ready, timeout=90) or found


def split_done(documents: Any, split_id: str) -> dict[str, Any]:
    """The split once it is done, waited for in the background."""

    def ready() -> Any:
        found = data(documents.get(f"/v1/documents/splits/{split_id}")) or {}
        return found if found.get("status") in ("done", "failed") else None

    return until(ready, timeout=90) or {}


def ai_steps(team: str, on: bool) -> bool:
    """Turns AI steps on for the acting team, as a builder may, and returns what the team had. The change moves the
    team's permission version, so each call signs in again."""
    with client("platform", "builder") as platform:
        listed = (data(platform.get("/v1/policies/aiSteps")) or {}).get("value")
        was = bool(listed.get(team)) if isinstance(listed, dict) else bool(listed)
        if was != on:
            platform.put("/v1/policies/aiSteps", json={"value": on})
        return was


def main() -> None:
    # The loan packet with a routing sheet of no known type on its end: the split answers it `unknown`, so it is a
    # notice with no team type to make and none to read it with.
    built = pw.script("make_loan_packet").build(small=True, cover=True)
    rules = pw.script("loan_packet_rules")
    docs = built.truth["documents"]
    answers = rules.read_answers()
    wanted: list[tuple[str | None, list[int]]] = [
        (pw.kind_of(rules.TEAM_TYPE.get(d["type"], d["type"])), list(range(d["pages"][0], d["pages"][1] + 1)))
        for d in docs
    ]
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
    if kind is None or wanted[-1][0] is not None:
        check("0 the packet holds a typed notice of several pages and ends with one of no type", False, wanted)
        return
    team = target_team()
    was = ai_steps(team, True)
    try:
        with (
            scratch() as run,
            client("files", "builder", run) as files,
            client("documents", "builder", run) as documents,
            client("agents", "builder") as agents,
        ):
            file_id = put_in_files(files, run.name("loan-packet.pdf"), built.pdf, purpose="case_attachment")
            # A team type for each kind of notice the packet holds, none for the one the split cannot type.
            for each in dict.fromkeys(k for k, _ in wanted if k is not None):
                field = {"key": f"{each}_ref", "type": "text"}
                made = documents.post("/v1/document-types", json={"id": each, "name": each, "fields": [field]})
                if made.status_code not in (201, 409):
                    check(f"0 the team type {each} is made", False, made.text[:200])

            asked = documents.post("/v1/documents/splits", json={"fileId": file_id})
            found = split_done(documents, data(asked)["id"]) if asked.status_code == 202 else {}
            check(
                "1 the packet is split into the notices it holds, each with its pages",
                asked.status_code == 202 and pw.layout(found) == wanted,
                {"status": asked.status_code, "got": pw.layout(found)[:4], "want": wanted[:4]},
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
                and field.get("value") == answers.get(pages[0], ("", ""))[1],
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

            definitions = (pw.notice_workflow(), pw.packet_workflow())
            try:
                published = []
                for d in definitions:
                    saved = agents.post("/v1/workflows/definitions", json={"definition": d})
                    live = agents.post(f"/v1/workflows/definitions/{d['id']}/publish-requests", json={})
                    published.append((saved.status_code, live.status_code, (data(live) or {}).get("status")))
                check(
                    "4 a builder publishes the workflow that reads one notice and the one that splits a packet",
                    published == [(201, 201, "approved")] * 2,
                    published,
                )

                def get_run(run_id: str) -> dict[str, Any]:
                    return data(agents.get(f"/v1/runs/{run_id}")) or {}

                def start() -> str:
                    body = {"workflowId": pw.PARENT, "input": {"fileId": file_id}}
                    return str((data(agents.post("/v1/runs", json=body)) or {}).get("runId"))

                def children() -> list[dict[str, Any]]:
                    return every_page(agents, "/v1/runs", workflowId=pw.CHILD, pageSize=50)

                parent, kids = pw.drive(start, get_run, children)
                pw.prove(parent, kids, wanted, answers, 5)
            finally:
                for d in definitions:
                    agents.post(f"/v1/workflows/definitions/{d['id']}/pause")
    finally:
        ai_steps(team, was)


main()
finish()
