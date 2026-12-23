"""uc-080 a banker asks an agent and gets an answer cited by page and section from uploaded PDFs, api layer:
docs/usecases/kb-service/knowledge-cited-answers.md. kb-service and agents-service run on the use case's own ports and
database; agents-service runs the scripted model, so no provider is called."""

from __future__ import annotations

import io
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
from PIL import Image
from reportlab.lib import pdfencrypt
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Flowable, PageBreak, Paragraph, SimpleDocTemplate
from usecase_harness import in_team, KB_PORT, agents, check, data, every_page, finish, kb, put_in_files, save_agent, sse, until, new_agent

# The team kb-service's dev caller makes the base in (team_ops): a chat sees only its own team's bases.
TEAM = in_team("team_ops")

RUN = int(time.time())
# Whether this machine's documents-service reads scans: where it cannot, a scanned page fails with plain words.
OCR = shutil.which("tesseract") is not None
OWNER = "maya@harborpine.example"
QUESTION = "How many mortgage payments can a borrower who lost their job defer?"


def pdf(title: str, sections: list[tuple[str, str]], metadata_title: str | None = None) -> bytes:
    styles = getSampleStyleSheet()
    out = io.BytesIO()
    story: list[Flowable] = [Paragraph(title, styles["Title"])]
    for n, (heading, body) in enumerate(sections):
        story += [PageBreak()] if n else []
        story += [Paragraph(heading, styles["Heading1"]), Paragraph(body, styles["BodyText"])]
    SimpleDocTemplate(out, pagesize=A4, title=metadata_title or title).build(story)
    return out.getvalue()


def scanned() -> bytes:
    """A blank scanned page: no text layer, and nothing for OCR to read."""
    out = io.BytesIO()
    Image.new("RGB", (620, 877), "white").save(out, "PDF", resolution=75.0)
    return out.getvalue()


def encrypted(user_password: str) -> bytes:
    """A PDF encrypted with `user_password`; with none it opens freely and only printing and copying are restricted."""
    out = io.BytesIO()
    lock = pdfencrypt.StandardEncryption(user_password, ownerPassword="owner-only", canPrint=0, canCopy=0)
    page = canvas.Canvas(out, encrypt=lock)
    page.drawString(72, 720, "Salary band B4 runs from 72,000 to 88,000.")
    page.save()
    return out.getvalue()


HARDSHIP = pdf(
    "Mortgage Hardship Policy",
    [
        ("1 Eligibility", "A borrower who lost their job may defer up to three mortgage payments in a year."),
        ("2 Interest", "Deferred interest is capitalised into the loan balance at the end of the deferral."),
    ],
    # Many PDF tools write this as the metadata title; a citation names the file instead.
    metadata_title="(anonymous)",
)
RATES = pdf(
    "Rate Sheet", [("1 Fixed rates", "The five-year fixed mortgage rate is 4.89 percent for insured borrowers.")]
)
RATES_V2 = pdf("Rate Sheet", [("1 Fixed rates", "The five-year fixed mortgage rate is now 5.19 percent.")])


def upload(k: Any, source_id: str, name: str, body: bytes) -> dict[str, Any]:
    """Into Files first, then added to the source by id, as the console does."""
    file_id = put_in_files(k.files_url, name, body)
    return data(k.post(f"/v1/sources/{source_id}/files", json={"fileIds": [file_id]}))[0]


def ask(k: Any, kb_id: str, question: str) -> dict[str, Any]:
    return data(k.post(f"/v1/knowledge-bases/{kb_id}/query", json={"question": question}))


def agent(api: Any, name: str, collections: list[str]) -> str:
    made = data(
        api.post("/v1/agents", json=new_agent(f"{name} {RUN}", "Answers lending questions"), headers=TEAM)
    )
    saved = data(save_agent(api, made["id"], {"collections": collections}, headers=TEAM))
    body = {"version": saved["version"], "note": "uc-080"}
    api.post(f"/v1/agents/{made['id']}/publish-requests", json=body, headers=TEAM)
    return str(made["id"])


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="uc-080-") as files, kb(Path(files)) as k:
        refused = k.post("/v1/knowledge-bases", json={"name": f"Lending {RUN}"})
        check(
            "a knowledge base without an owner is refused (collection_without_owner)",
            refused.status_code == 400 and refused.json()["error"]["code"] == "collection_without_owner",
            refused.text[:200],
        )
        made = data(k.post("/v1/knowledge-bases", json={"name": f"Lending {RUN}", "owner": OWNER}))
        kb_id = made["id"]
        src = data(
            k.post(
                "/v1/sources",
                json={"type": "file", "name": f"Lending PDFs {RUN}", "collection": "Lending", "kbIds": [kb_id]},
            )
        )
        uploads = (
            ("hardship.pdf", HARDSHIP),
            ("rates.pdf", RATES),
            ("scan.pdf", scanned()),
            ("salary-bands.pdf", encrypted("open-sesame")),
            ("restricted.pdf", encrypted("")),
        )
        for name, body in uploads:
            upload(k, src["id"], name, body)
        run = data(k.post(f"/v1/sources/{src['id']}/sync"))
        items = {i["path"]: i for i in every_page(k, f"/v1/sources/{src['id']}/items")}
        check(
            "sync indexes the two text PDFs with their pages",
            items["hardship.pdf"]["status"] == "indexed"
            and items["hardship.pdf"]["pageCount"] == 2
            and items["rates.pdf"]["status"] == "indexed",
            {k2: (v["status"], v.get("pageCount")) for k2, v in items.items()},
        )
        # A scan is read in the background; its item is settled when documents-service reports the reading's end.
        scan = until(
            lambda: next(
                (i for i in every_page(k, f"/v1/sources/{src['id']}/items")
                 if i["path"] == "scan.pdf" and i["status"] != "processing"),
                None,
            )
        )  # fmt: skip
        reason = str((scan or {}).get("error", ""))
        if OCR:
            # Read by OCR the blank page holds no text: a drawing, indexed with no passages and a plain warning.
            warning = str((scan or {}).get("warning", ""))
            status = (scan or {}).get("status")
            check(
                "the scan with no text, even by OCR, does not hold up the sync and is then indexed with a warning",
                run["counts"].get("reading") == 1
                and status == "indexed"
                and warning.startswith("No text was found")
                and "_" not in warning
                and "OCR" not in warning,
                {"run": run["status"], "counts": run["counts"], "scan": status, "warning": warning},
            )
        else:
            check(
                "the scan with no text, with no OCR here, does not hold up the sync and then fails with its reason",
                run["counts"].get("reading") == 1 and "no text" in reason,
                {"run": run["status"], "counts": run["counts"], "scan": reason},
            )
            check(
                "the scan's reason is plain words with no internal code or term and says what to upload instead",
                "_" not in reason.split(":", maxsplit=1)[0]
                and "OCR" not in reason
                and "Upload a PDF with selectable text, or the original document." in reason,
                reason,
            )
        locked = until(
            lambda: next(
                (i for i in every_page(k, f"/v1/sources/{src['id']}/items")
                 if i["path"] == "salary-bands.pdf" and i["status"] in ("indexed", "failed")),
                None,
            )
        )  # fmt: skip
        said = str((locked or {}).get("error", ""))
        check(
            "a password-locked PDF says it is locked and asks for a copy without a password, not that it is damaged",
            (locked or {}).get("status") == "failed" and "password" in said.lower() and "damaged" not in said,
            said,
        )
        check(
            "a PDF that opens without a password, printing and copying restricted, is indexed",
            items["restricted.pdf"]["status"] == "indexed",
            items["restricted.pdf"],
        )
        # Settling the scan must not ask documents-service to read it again: a failed reading (no OCR installed) asked for
        # again is read afresh, fails and is reported again, and the two services loop with the item never settled.
        seen = []
        with httpx.Client(base_url=k.documents_url, headers=TEAM, timeout=30) as documents:
            for _ in range(8):
                got = documents.get(f"/v1/documents/readings/{(scan or {}).get('externalId')}")
                seen.append(got.json().get("data", {}).get("status") if got.status_code == 200 else got.status_code)
                time.sleep(0.5)
        check(
            "the scan's reading is read once and stays finished (no reading asked for again)",
            len(set(seen)) == 1 and seen[0] in ("done", "failed"),
            seen,
        )

        answer = ask(k, kb_id, QUESTION)
        top = answer["citations"][0] if answer["citations"] else {}
        check(
            "a question cites the hardship policy by its file name, page and section",
            top.get("title") == "hardship.pdf"
            and top.get("page") == 1
            and "Eligibility" in top.get("section", ""),
            top,
        )
        nothing = ask(k, kb_id, "What will the weather be in Lisbon tomorrow?")
        check(
            "a question nothing answers returns no passage",
            nothing["citations"] == [] and nothing.get("noAnswer"),
            nothing,
        )

        upload(k, src["id"], "rates.pdf", RATES_V2)
        data(k.post(f"/v1/sources/{src['id']}/sync"))
        rates = ask(k, kb_id, "five-year fixed mortgage rate")
        texts = " ".join(c["snippet"] for c in rates["citations"])
        check(
            "after v2 of the rate sheet, only v2 is cited and the old rate is gone",
            {c["version"] for c in rates["citations"]} == {"v2"} and "5.19" in texts and "4.89" not in texts,
            rates["citations"],
        )
        changes = data(k.get("/v1/knowledge-changes", params={"view": "resolved", "kbId": kb_id}))["data"]
        check(
            "the Changes feed shows who replaced the rate sheet, from v1 to v2",
            len(changes) == 1 and (changes[0]["fromVersion"], changes[0]["toVersion"]) == ("v1", "v2"),
            changes,
        )

        with agents(kb_url=f"http://127.0.0.1:{KB_PORT}") as api:
            granted = agent(api, "Lending Helper", [kb_id])
            ungranted = agent(api, "Card Helper", [])
            thread = data(api.post("/chat/threads", json={"agentId": granted, "kbIds": [kb_id]}, headers=TEAM))
            res = api.post(
                f"/chat/threads/{thread['id']}/messages",
                json={"content": QUESTION},
                headers={**TEAM, "Accept": "text/event-stream"},
            )
            events = sse(res.text)
            cited = next((e["citations"] for e in events if e.get("type") == "citations"), [])
            check(
                "the granted agent's chat reply cites the policy with page and section",
                bool(cited) and cited[0].get("page") == 1 and "Eligibility" in cited[0].get("section", ""),
                {"types": [e.get("type") for e in events], "cited": cited},
            )
            check("the thread names the knowledge base", thread.get("kbNames") == [made["name"]], thread)
            other = api.post("/chat/threads", json={"agentId": ungranted, "kbIds": [kb_id]}, headers=TEAM)
            check(
                "an agent not granted the knowledge base cannot open a thread on it",
                other.status_code in (403, 422) and "cannot search" in other.text,
                other.text[:200],
            )
    finish()


if __name__ == "__main__":
    main()
