# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-080 a banker's answer is cited by page and section from uploaded PDFs, api layer:
docs/usecases/knowledge/cite-the-answer/page.md. The checks the SDK and CLI tabs cannot make: PDF pages, a scan with no
text, the Changes feed and an agent's chat reply. The agents service answers on the scripted model, so no provider is
called; nothing here is safe on a deployed host for that reason."""

from __future__ import annotations

import hashlib
import io
import time
from typing import Any

from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Flowable, PageBreak, Paragraph, SimpleDocTemplate
from usecase_harness import check, client, data, every_page, finish, new_agent, person, save_agent, scratch, until

QUESTION = "How many mortgage payments can a borrower who lost their job defer?"


def pdf(title: str, sections: list[tuple[str, str]]) -> bytes:
    styles = getSampleStyleSheet()
    out = io.BytesIO()
    story: list[Flowable] = [Paragraph(title, styles["Title"])]
    for n, (heading, body) in enumerate(sections):
        story += [PageBreak()] if n else []
        story += [Paragraph(heading, styles["Heading1"]), Paragraph(body, styles["BodyText"])]
    SimpleDocTemplate(out, pagesize=A4, title=title).build(story)
    return out.getvalue()


def scanned() -> bytes:
    """A blank scanned page: no text layer, and nothing for OCR to read."""
    out = io.BytesIO()
    Image.new("RGB", (620, 877), "white").save(out, "PDF", resolution=75.0)
    return out.getvalue()


HARDSHIP = pdf(
    "Mortgage Hardship Policy",
    [
        ("1 Eligibility", "A borrower who lost their job may defer up to three mortgage payments in a year."),
        ("2 Interest", "Deferred interest is capitalised into the loan balance at the end of the deferral."),
    ],
)
RATES = pdf(
    "Rate Sheet", [("1 Fixed rates", "The five-year fixed mortgage rate is 4.89 percent for insured borrowers.")]
)
RATES_V2 = pdf("Rate Sheet", [("1 Fixed rates", "The five-year fixed mortgage rate is now 5.19 percent.")])


made: list[str] = []  # the files uploaded: the base and its source go, the files stay


def upload(files: Any, k: Any, source_id: str, name: str, body: bytes) -> dict[str, Any]:
    """Into Files first, then added to the source by id, as the console does."""
    meta = {"name": name, "size": len(body), "mime": "application/pdf", "purpose": "knowledge_source"}
    ticket = data(files.post("/v1/files/uploads", json={**meta, "digest": hashlib.sha256(body).hexdigest()}))
    put = files.put(ticket["uploadUrl"], content=body, **{"headers": ticket.get("headers") or {}})
    check(f"{name} reaches Files", put.status_code < 300, put.status_code)
    file_id = data(files.post(f"/v1/files/uploads/{ticket['fileId']}/complete"))["file"]["id"]
    made.append(file_id)
    return data(k.post(f"/v1/sources/{source_id}/files", json={"fileIds": [file_id]}))[0]


def ask(k: Any, kb_id: str, question: str) -> dict[str, Any]:
    return data(k.post(f"/v1/knowledge-bases/{kb_id}/query", json={"question": question}))


def main() -> None:
    with (
        scratch() as run,
        client("kb", "builder", run) as k,
        client("files", "builder", run) as files,
        client("documents", "builder", run) as documents,
        client("agents", "builder", run) as api,
    ):
        made = data(k.post("/v1/knowledge-bases", json={"name": run.name("Lending"), "owner": person("builder")}))
        kb_id = made["id"]
        src = data(
            k.post(
                "/v1/sources",
                json={"type": "file", "name": run.name("Lending PDFs"), "collection": "Lending", "kbIds": [kb_id]},
            )
        )
        for name, body in (("hardship.pdf", HARDSHIP), ("rates.pdf", RATES), ("scan.pdf", scanned())):
            upload(files, k, src["id"], run.name(name), body)
        sync = data(k.post(f"/v1/sources/{src['id']}/sync"))
        items = {i["path"]: i for i in every_page(k, f"/v1/sources/{src['id']}/items")}
        hardship, rates = items[run.name("hardship.pdf")], items[run.name("rates.pdf")]
        check(
            "1 sync indexes the two text PDFs with their pages",
            hardship["status"] == "indexed" and hardship["pageCount"] == 2 and rates["status"] == "indexed",
            {path: (v["status"], v.get("pageCount")) for path, v in items.items()},
        )
        # A scan is read in the background; its item is settled when documents-service reports the reading's end.
        scan = until(
            lambda: next(
                (i for i in every_page(k, f"/v1/sources/{src['id']}/items")
                 if i["path"] == run.name("scan.pdf") and i["status"] != "processing"),
                None,
            )
        )  # fmt: skip
        check(
            "2 the scan with no text, even by OCR, does not hold up the sync and then fails with its reason",
            sync["counts"].get("reading") == 1 and str((scan or {}).get("error", "")).startswith("no_text_layer"),
            {"run": sync["status"], "counts": sync["counts"], "scan": (scan or {}).get("error")},
        )
        # Settling the scan must not ask documents-service to read it again: a failed reading asked for again is read
        # afresh, fails and is reported again, and the two services loop with the item never settled.
        seen = []
        for _ in range(8):
            got = documents.get(f"/v1/documents/readings/{(scan or {}).get('externalId')}")
            seen.append(data(got).get("status") if got.status_code == 200 else got.status_code)
            time.sleep(0.5)
        check(
            "3 the scan's reading is read once and stays finished (no reading asked for again)",
            len(set(seen)) == 1 and seen[0] not in ("reading", "processing"),
            seen,
        )

        top = (ask(k, kb_id, QUESTION)["citations"] or [{}])[0]
        check(
            "4 a question cites the hardship policy by page and section",
            top.get("title") == "Mortgage Hardship Policy" and top.get("page") == 1 and "Eligibility" in top.get("section", ""),
            top,
        )

        upload(files, k, src["id"], run.name("rates.pdf"), RATES_V2)
        data(k.post(f"/v1/sources/{src['id']}/sync"))
        newer = ask(k, kb_id, "five-year fixed mortgage rate")
        texts = " ".join(c["snippet"] for c in newer["citations"])
        check(
            "5 after v2 of the rate sheet, only v2 is cited and the old rate is gone",
            {c["version"] for c in newer["citations"]} == {"v2"} and "5.19" in texts and "4.89" not in texts,
            newer["citations"],
        )
        changes = data(k.get("/v1/knowledge-changes", params={"view": "resolved", "kbId": kb_id}))["data"]
        check(
            "6 the Changes feed shows who replaced the rate sheet, from v1 to v2",
            len(changes) == 1 and (changes[0]["fromVersion"], changes[0]["toVersion"]) == ("v1", "v2"),
            changes,
        )

        def agent(name: str, collections: list[str]) -> str:
            res = api.post("/v1/agents", json=new_agent(run.name(name), "Answers lending questions"))
            check(f"the agent {name} is made", res.status_code == 201, res.text[:300])
            created = data(res)
            saved = data(save_agent(api, created["id"], {"collections": collections}))
            api.post(f"/v1/agents/{created['id']}/publish-requests", json={"version": saved["version"], "note": "uc-080"})
            return str(created["id"])

        granted, ungranted = agent("Lending Helper", [kb_id]), agent("Card Helper", [])
        thread = data(api.post("/chat/threads", json={"agentId": granted, "kbIds": [kb_id]}))
        # The reply's citation is ui check 4: the stack `make up` starts answers on a fake provider that does not cite.
        check("7 the thread names the knowledge base", thread.get("kbNames") == [made["name"]], thread)
        other = api.post("/chat/threads", json={"agentId": ungranted, "kbIds": [kb_id]})
        check(
            "8 an agent not granted the knowledge base cannot open a thread on it",
            other.status_code in (403, 422) and "cannot search" in other.text,
            other.text[:200],
        )
        # The source and the base go first: a file a source still reads is refused (409).
        run.cleanup(only=k)
        for file_id in made:
            files.delete(f"/v1/files/{file_id}")
        check("9 the uploaded files are deleted with the run", all(files.get(f"/v1/files/{i}").status_code == 404 for i in made), made)
    finish()


if __name__ == "__main__":
    main()
