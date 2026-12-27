# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1320 A masking team never reads a real number from a document, api layer:
docs/usecases/files-and-documents/a-masking-team-never-reads-a-real-number.md.

Own services and a scripted model: files-service with scanning off, platform-service for the teams' policies,
models-service on the fake OpenAI, documents-service and kb-service. Two teams of one workspace: North (team_ops) and
South (team_cards); neither changed the personal data policy, so both mask. The two files are drawn here, as text-layer
PDFs, so no OCR runs. The fake model answers the invoice's two fields as printed and declines the letter with words
that quote it, so this proves what a person, a service and another team are served, not what a model reads. A member
of a masking team reads a file with a saved document type, so North saves one for the invoice and one for the letter."""

from __future__ import annotations

import json
import tempfile
import traceback
from pathlib import Path
from typing import Any

import httpx
from masked_documents import (
    ACCOUNT,
    CARRIER,
    CLINIC_LETTER,
    FREIGHT_INVOICE,
    INVOICE_NAME,
    LETTER_NAME,
    PHONE,
    REAL,
    SENTENCE,
    SSN,
)
from usecase_harness import (
    PLATFORM_INTERNAL_PORT,
    bearer,
    check,
    data,
    documents as documents_service,
    fake_openai,
    finish,
    free_port,
    in_team,
    kb,
    models,
    platform,
    put_in_files,
    service_headers,
    signed_in,
    until,
)

NORTH, SOUTH = in_team("team_ops"), in_team("team_cards")
# A service reading for North, as a workflow step or the knowledge index does: it is handed the values as read.
AS_SERVICE = service_headers("documents", scopes=["documents:view", "documents:run", "documents:edit"], team="team_ops")
READINGS, LAYOUT, EXTRACTIONS = "/v1/documents/readings", "/v1/documents/layout", "/v1/documents/extractions"
TYPES = "/v1/document-types"

CARRIER_TYPED = "Bluewater Freight Ltd"
CARRIER_RESENT = "Bluewater Freight Holdings"
FIELDS: list[dict[str, Any]] = [{"key": "accountNumber", "type": "text"}, {"key": "carrier", "type": "text"}]
VISIT: list[dict[str, Any]] = [{"key": "nextVisit", "type": "text", "required": True}]
DECLINED_WORDS = "The model declined to read this file."
# North's two saved document types: the definitions that say which field of a read holds personal data.
INVOICE_TYPE = {"id": "uc1320_freight_invoice", "name": "Freight invoice (uc-1320)", "fields": FIELDS}
LETTER_TYPE = {"id": "uc1320_clinic_letter", "name": "Clinic letter (uc-1320)", "fields": VISIT}
# What a member gets in place of a quote.
HIDDEN = "••••"
OWN_FIELDS_WORDS = (
    "Your team hides personal data, so the values of fields you name yourself would be hidden from you. "
    "Read the file with a saved document type."
)


def model_rules(into: Path) -> Path:
    """The scripted model: the invoice's two fields answered as printed, and the letter declined with words that
    repeat a line of it, as a model's refusal can."""
    read = {
        "accountNumber": {"value": ACCOUNT, "quote": ACCOUNT, "page": 1},
        "carrier": {"value": CARRIER, "quote": f"Carrier {CARRIER}", "page": 1},
    }
    rules = [
        {"when": r"^Fields:.*- accountNumber \(", "tool": "final_result", "arguments": read},
        {"when": r"^Fields:.*- nextVisit \(", "ends": "declined", "text": f"I will not read a patient's letter: {SENTENCE}"},
    ]  # fmt: skip
    into.mkdir(parents=True, exist_ok=True)
    (into / "script.json").write_text(json.dumps({"rules": rules}))
    return into


def shown(*answers: httpx.Response) -> list[str]:
    """The real values that read anywhere in the answers, in page text, blocks, cells, words or anything else."""
    return sorted({v for a in answers for v in REAL if v in a.text})


def served(documents: httpx.Client, file_id: str, headers: dict[str, str]) -> dict[str, httpx.Response]:
    """The file asked of every route that returns what was read from a page, as `headers` say who asks."""
    # The layout's own reading is the one made with OCR off, so once it is made the reading is asked by that setting too.
    return {
        "POST readings": documents.post(READINGS, json={"fileId": file_id}, headers=headers),
        "GET readings": documents.get(f"{READINGS}/{file_id}", headers=headers),
        "POST layout": documents.post(LAYOUT, json={"fileId": file_id}, headers=headers),
        "GET readings page 1": documents.get(f"{READINGS}/{file_id}", params={"page": 1}, headers=headers),
        "GET readings ocr off": documents.get(f"{READINGS}/{file_id}", params={"ocr": "off"}, headers=headers),
        "GET layout": documents.get(f"{LAYOUT}/{file_id}", headers=headers),
        "GET layout page 1": documents.get(f"{LAYOUT}/{file_id}", params={"page": 1}, headers=headers),
    }


def texts(layout: httpx.Response) -> tuple[int, int, int]:
    """How many blocks, table cells and words a layout answer holds, so an empty layout cannot pass as a masked one."""
    found = data(layout) or {}
    blocks = found.get("blocks") or []
    return len(blocks), sum(len(b.get("cells") or []) for b in blocks), len(found.get("words") or [])


def values(read: dict[str, Any]) -> dict[str, Any]:
    return {k: (f or {}).get("value") for k, f in (read.get("fields") or {}).items()}


def quotes(read: dict[str, Any]) -> dict[str, Any]:
    return {k: ((f or {}).get("citation") or {}).get("quote") for k, f in (read.get("fields") or {}).items()}


def main() -> None:
    with (
        tempfile.TemporaryDirectory(prefix="uc1320-") as tmp,
        platform() as (people, _inner),
        fake_openai(model_rules(Path(tmp) / "fake-model")) as fake,
        models({"OPS_MODELS_FAKE_OPENAI_URL": fake}) as models_url,
        kb(Path(tmp) / "files", models_url=models_url, platform_url=str(people.base_url).rstrip("/")) as k,
        httpx.Client(base_url=k.files_url, headers=NORTH, timeout=60) as files,
        httpx.Client(base_url=k.documents_url, timeout=180) as documents,
    ):
        letter = put_in_files(files, LETTER_NAME, CLINIC_LETTER, purpose="case_attachment")
        invoice = put_in_files(files, INVOICE_NAME, FREIGHT_INVOICE, purpose="case_attachment")
        mine = (letter, invoice)

        for file_id in mine:
            documents.post(READINGS, json={"fileId": file_id}, headers=NORTH)
        read = {
            f: until(
                lambda f=f: (
                    (r := documents.get(f"{READINGS}/{f}", headers=NORTH)).status_code == 200
                    and data(r)["status"] in ("done", "failed")
                    and r
                ),
                timeout=90,
            )
            for f in mine
        }
        done = [r is not None and data(r)["status"] == "done" for r in read.values()]
        letter_text = "\n".join(p.get("text", "") for p in (data(read[letter]).get("pages") if read[letter] else []))
        check(
            "1 a member of North reads both files: the letter's sentence is there, the phone number, the social "
            "security number and the account number are nowhere",
            all(done) and SENTENCE in letter_text and not shown(*[r for r in read.values() if r]),
            {"done": done, "sentence": SENTENCE in letter_text, "shown": shown(*[r for r in read.values() if r])},
        )

        layouts = {
            f: {name: r for name, r in served(documents, f, NORTH).items() if "layout" in name or "off" in name}
            for f in mine
        }
        every = [r for per in layouts.values() for r in per.values()]
        sizes = {name: texts(r) for name, r in layouts[invoice].items() if "layout" in name}
        check(
            "2 the same member reads each file's layout, whole and page 1: the three values are in no block, cell or "
            "word",
            all(r.status_code == 200 for r in every)
            and all(blocks and cells and words for blocks, cells, words in sizes.values())
            and not shown(*every),
            {
                "status": {name: r.status_code for per in layouts.values() for name, r in per.items()},
                "invoice blocks, cells, words": sizes,
                "shown": {name: shown(r) for per in layouts.values() for name, r in per.items() if shown(r)},
            },
        )

        # One page asked for alone, by the same route.
        alone = {f: documents.get(f"{READINGS}/{f}", params={"page": 1}, headers=NORTH) for f in mine}
        alone_pages = {f: (data(r) or {}).get("pages") or [] for f, r in alone.items()}
        check(
            "11 the same member reads page 1 of each file on its own: its words are there, the three values are nowhere, "
            "and the page reads as it does in the whole file",
            all(r.status_code == 200 for r in alone.values())
            and all(pages == (data(read[f]) or {}).get("pages") for f, pages in alone_pages.items())
            and [len(pages) for pages in alone_pages.values()] == [1, 1]
            and SENTENCE in alone[letter].text
            and CARRIER in alone[invoice].text
            and not shown(*alone.values()),
            {
                "status": [r.status_code for r in alone.values()],
                "pages": [len(pages) for pages in alone_pages.values()],
                "shown": {f: shown(r) for f, r in alone.items() if shown(r)},
            },
        )

        real = {f: served(documents, f, AS_SERVICE) for f in mine}
        missing = {
            f"{name} {what}": [v for v in wanted if v not in r.text]
            for f, what, wanted in ((letter, LETTER_NAME, (PHONE, SSN)), (invoice, INVOICE_NAME, (ACCOUNT,)))
            for name, r in real[f].items()
            if r.status_code != 200 or any(v not in r.text for v in wanted)
        }
        check(
            "3 a service reading for North is handed all three values as printed, on every one of those routes",
            not missing,
            {"missing": missing, "status": {n: r.status_code for per in real.values() for n, r in per.items()}},
        )

        printed = (*REAL, SENTENCE, CARRIER, "Riverbend", "Freight invoice")
        # A key is known only where sign-in is platform-service's, so a documents-service with that sign-in is asked.
        platform_url = str(people.base_url).rstrip("/")
        member = bearer(signed_in(people, "j.richardson@harborpine.example"), "team_ops")
        team_admin = bearer(signed_in(people, "p.shah@harborpine.example"), "team_ops")
        made_key = people.post(
            "/v1/api-keys", json={"name": "uc1320 reader", "scopes": ["read", "write"]}, headers=team_admin
        )
        as_key = {"X-Api-Key": str((data(made_key) or {}).get("secret"))}
        with documents_service(
            str(files.base_url).rstrip("/"),
            platform_url=platform_url,
            env={"OPS_AUTH_MODE": "platform", "OPS_PLATFORM_INTERNAL_PORT": str(PLATFORM_INTERNAL_PORT)},
            port=free_port(),
        ) as signed:
            by_key = {
                f"{name} {f}": r
                for f in mine
                for name, r in served(signed, f, as_key).items()
            }
            by_member = {f"{name} {f}": r for f in mine for name, r in served(signed, f, member).items()}
        check(
            "12 an API key of North asks those routes and is refused each time, with none of the files' text, while a "
            "signed-in member of North reads them there with the three values hidden",
            made_key.status_code in (200, 201)
            and all(r.status_code == 403 for r in by_key.values())
            and not any(p in r.text for r in by_key.values() for p in printed)
            and all(r.status_code == 200 for r in by_member.values())
            and not shown(*by_member.values()),
            {
                "made": made_key.status_code,
                "key": {name: (r.status_code, r.text[:160]) for name, r in by_key.items()},
                "member": {name: r.status_code for name, r in by_member.items()},
                "shown": {name: shown(r) for name, r in by_member.items() if shown(r)},
            },
        )

        other = {
            f"{name} {what}": r
            for f, what in ((letter, LETTER_NAME), (invoice, INVOICE_NAME))
            for name, r in (
                served(documents, f, SOUTH)
                | {"GET page image": documents.get(f"{READINGS}/{f}/pages/1/image", headers=SOUTH)}
            ).items()
        }
        check(
            "4 a member of South asks the reading, layout and page image routes for North's files: 404 each time, with "
            "none of the files' text",
            all(r.status_code == 404 for r in other.values())
            and not any(p in r.text for r in other.values() for p in printed),
            {
                "not 404": {name: r.status_code for name, r in other.items() if r.status_code != 404},
                "text": {
                    name: [p for p in printed if p in r.text] for name, r in other.items() if r.status_code != 404
                },
            },
        )

        theirs = put_in_files(k.files_url, LETTER_NAME, CLINIC_LETTER, purpose="case_attachment", headers=SOUTH)
        before = documents.post(READINGS, json={"fileId": theirs}, headers=SOUTH)
        deleted = files.delete(f"/v1/files/{letter}")
        gone = documents.get(f"{READINGS}/{letter}", headers=NORTH)
        after = documents.get(f"{READINGS}/{theirs}", headers=SOUTH)
        again = documents.post(LAYOUT, json={"fileId": theirs}, headers=SOUTH)
        after_text = "\n".join(p.get("text", "") for p in (data(after) or {}).get("pages") or [])
        check(
            "5 South uploads the same letter and reads it; North deletes its own copy, and South's still reads",
            theirs != letter
            and before.status_code == 200
            and deleted.status_code in (200, 204)
            and gone.status_code == 404
            and after.status_code == 200
            and (data(after) or {}).get("status") == "done"
            and SENTENCE in after_text
            and again.status_code == 200
            and not shown(before, after, again),
            {
                "ids": (letter, theirs),
                "before": before.status_code,
                "deleted": deleted.status_code,
                "North's own": gone.status_code,
                "after": (after.status_code, after.text[:200]),
                "layout": again.status_code,
                "shown": shown(before, after, again),
            },
        )

        # Fields the member names in the request are refused; the same fields as a saved document type are read.
        own = documents.post(EXTRACTIONS, json={"fileId": invoice, "fields": FIELDS, "ocr": False}, headers=NORTH)
        refused = (own.json() if own.status_code == 400 else {}).get("error") or {}
        made = documents.post(TYPES, json=INVOICE_TYPE, headers=NORTH)
        asked = documents.post(
            EXTRACTIONS, json={"fileId": invoice, "documentTypeId": INVOICE_TYPE["id"], "ocr": False}, headers=NORTH
        )
        started = data(asked) or {}
        base = f"{EXTRACTIONS}/{started.get('id')}"
        member, service = (data(documents.get(base, headers=h)) or {} for h in (NORTH, AS_SERVICE))
        seen, stored = values(member), values(service)
        placeholder = seen.get("accountNumber")
        # The record as the member reads it, sent back whole with one value typed over.
        record = [
            {"field": "accountNumber", "value": placeholder},
            {"field": "carrier", "value": CARRIER_TYPED},
        ]
        saved = documents.post(f"{base}/corrections", json={"corrections": record}, headers=NORTH)
        now_seen = values(data(documents.get(base, headers=NORTH)) or {})
        now_stored = values(data(documents.get(base, headers=AS_SERVICE)) or {})
        check(
            "6 fields the member names are refused; read with a saved document type, the member sends the invoice's "
            "record back as shown with only the carrier changed: saved, the carrier is the new value, and the account "
            "number is still the real one for a service; every quote is hidden from the member and shown to the service",
            own.status_code == 400
            and refused.get("code") == "validation_failed"
            and refused.get("message") == OWN_FIELDS_WORDS
            and made.status_code == 201
            and started.get("status") == "done"
            and stored == {"accountNumber": ACCOUNT, "carrier": CARRIER}
            and quotes(member) == {"accountNumber": HIDDEN, "carrier": HIDDEN}
            and quotes(service) == {"accountNumber": ACCOUNT, "carrier": f"Carrier {CARRIER}"}
            and isinstance(placeholder, str)
            and placeholder != ACCOUNT
            and ACCOUNT not in asked.text
            and saved.status_code == 200
            and ACCOUNT not in saved.text
            and now_seen == {"accountNumber": placeholder, "carrier": CARRIER_TYPED}
            and now_stored == {"accountNumber": ACCOUNT, "carrier": CARRIER_TYPED},
            {
                "own fields": (own.status_code, own.text[:300]),
                "type": (made.status_code, made.text[:200] if made.status_code != 201 else ""),
                "read": (asked.status_code, started.get("status"), started.get("error")),
                "seen": seen,
                "stored": stored,
                "quotes": (quotes(member), quotes(service)),
                "saved": (saved.status_code, saved.text[:200]),
                "seen after": now_seen,
                "stored after": now_stored,
            },
        )

        alone = documents.post(
            f"{base}/corrections",
            json={"corrections": [{"field": "accountNumber", "value": placeholder}]},
            headers=NORTH,
        )
        kept = values(data(documents.get(base, headers=AS_SERVICE)) or {})
        check(
            "7 the placeholder sent alone as the account number's new value is refused with 400, and the value stays",
            alone.status_code == 400 and kept == now_stored and kept.get("accountNumber") == ACCOUNT,
            {"status": alone.status_code, "answer": alone.text[:200], "stored": kept},
        )

        # The member's connection drops before the answer to a save arrives, so the same record is sent again.
        again = [{"field": "accountNumber", "value": placeholder}, {"field": "carrier", "value": CARRIER_RESENT}]
        dropped = False
        try:
            documents.post(
                f"{base}/corrections", json={"corrections": again}, headers=NORTH, timeout=httpx.Timeout(30, read=0.001)
            )
        except httpx.ReadTimeout:
            dropped = True
        resent = documents.post(f"{base}/corrections", json={"corrections": again}, headers=NORTH)
        before = documents.get(base, headers=NORTH)
        # What a restart leaves: a documents-service that starts now, on what the first one stored.
        with documents_service(
            str(files.base_url).rstrip("/"), platform_url=str(people.base_url).rstrip("/"), port=free_port()
        ) as fresh:
            after = {who: fresh.get(base, headers=h) for who, h in (("member", NORTH), ("service", AS_SERVICE))}
        check(
            "7b a save whose answer was lost is sent again, and documents-service starts again: the member still reads "
            "the placeholder and no quote, and a service the real account number",
            dropped
            and resent.status_code == 200
            and values(data(before) or {}) == {"accountNumber": placeholder, "carrier": CARRIER_RESENT}
            and after["member"].status_code == 200
            and data(after["member"]) == data(before)
            and not shown(resent, before, after["member"])
            and values(data(after["service"]) or {}) == {"accountNumber": ACCOUNT, "carrier": CARRIER_RESENT},
            {
                "dropped": dropped,
                "resent": (resent.status_code, resent.text[:200]),
                "before": values(data(before) or {}),
                "after": {who: (r.status_code, values(data(r) or {})) for who, r in after.items()},
                "shown": shown(resent, before, after["member"]),
            },
        )

        # North chooses a failed read over a person's when the model gives no answer; back to the default afterwards.
        admin = bearer(signed_in(people, "w.kamau@harborpine.example"), "team_ops")
        policy = people.put("/v1/policies/extractAfterRetry", json={"value": "fail"}, headers=admin)
        # North deleted its letter in step 5, so it uploads the letter again for this read.
        letter_again = put_in_files(files, LETTER_NAME, CLINIC_LETTER, purpose="case_attachment")
        typed = documents.post(TYPES, json=LETTER_TYPE, headers=NORTH)
        failed = documents.post(
            EXTRACTIONS, json={"fileId": letter_again, "documentTypeId": LETTER_TYPE["id"], "ocr": False}, headers=NORTH
        )
        failed_id = (data(failed) or {}).get("id")
        later = [documents.get(f"{EXTRACTIONS}/{failed_id}", headers=who) for who in (NORTH, AS_SERVICE)]
        people.put("/v1/policies/extractAfterRetry", json={"value": "review"}, headers=admin)
        errors = [(data(r) or {}).get("error") or {} for r in (failed, *later)]
        check(
            "8 a read with a saved document type that the model declined, in words that quote the letter, fails with a fixed sentence and a code; the "
            "quote is in no answer",
            policy.status_code == 200
            and typed.status_code == 201
            and all((data(r) or {}).get("status") == "failed" for r in (failed, *later))
            and all(e.get("code") == "reply_declined" for e in errors)
            and all(str(e.get("message", "")).startswith(DECLINED_WORDS) for e in errors)
            and not any(SENTENCE in r.text for r in (failed, *later)),
            {
                "policy": policy.status_code,
                "type": (typed.status_code, typed.text[:200] if typed.status_code != 201 else ""),
                "status": [(r.status_code, (data(r) or {}).get("status")) for r in (failed, *later)],
                "errors": errors,
                "quoted": [SENTENCE in r.text for r in (failed, *later)],
            },
        )
    finish()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        check("uc-1320 api ran to its end", False, f"{type(e).__name__}: {e} | {traceback.format_exc(limit=3)[-600:]}")
        finish()
