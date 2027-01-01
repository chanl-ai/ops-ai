# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1342 start a document from a template, api layer: docs/usecases/files-service/start-a-document-from-a-template.md.
The files and documents services on the target, as the seeded roles: an admin loads two templates into the team, a viewer
makes a loan proposal from one and fills it in, a builder and the admin do not find the viewer's document, and the
second roles team, which loaded none, has no templates. Pages are counted in the PDF the product makes from the Word file,
so the target needs its converter. No model is called."""

from __future__ import annotations

import io
import json
import re
import struct
import zipfile
import zlib
from pathlib import Path
from typing import Any

from usecase_harness import check, client, finish, put_in_files, scratch, until

TEMPLATES = "/v1/files/written/templates"
WRITTEN = "/v1/files/written"
LOAN, REPORT = "tpl_loan-proposal", "tpl_monthly-report"
SECURES = "A first charge on the two ovens."


def body(res: Any) -> Any:
    try:
        return res.json().get("data")
    except ValueError:
        return None


def png() -> bytes:
    """A small green square, for a logo."""

    def chunk(kind: bytes, held: bytes) -> bytes:
        return struct.pack(">I", len(held)) + kind + held + struct.pack(">I", zlib.crc32(kind + held))

    rows = b"".join(b"\x00" + b"\x14\x3f\x33" * 16 for _ in range(16))
    head = struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def inside(word: bytes, part: str) -> str:
    if not word:
        return ""
    with zipfile.ZipFile(io.BytesIO(word)) as z:
        return "\n".join(z.read(n).decode() for n in z.namelist() if n.startswith(part) and n.endswith(".xml"))


def left(answer: Any) -> int | None:
    return ((answer or {}).get("toFill") or {}).get("count")


def main() -> None:
    with (
        scratch() as run,
        client("files", "admin", run) as admin,
        client("files", "viewer", run) as fs,
        client("files", "builder", run) as colleague,
        client("files", "admin", run, team=2) as elsewhere,
        client("documents", "viewer", run) as docs,
    ):
        title = f"Loan proposal for Alder Street Bakery {run.prefix}"
        doc = "wri_missing"

        def read() -> dict[str, Any]:
            return body(fs.get(f"{WRITTEN}/{doc}")) or {}

        def save(ops: list[dict[str, Any]], **writer: str) -> dict[str, Any]:
            by = writer or {"sittingId": run.name("sitting")}
            res = fs.post(f"{WRITTEN}/{doc}/edits", json={"baseRevision": read().get("revision"), "ops": ops, **by})
            return (body(res) or {}) if res.status_code == 200 else {"refused": [res.status_code, res.text[:300]]}

        def download(name: str, form: str) -> bytes:
            """The viewer asks for the newest version in `form`, waits for it and fetches it."""
            asked = docs.post(f"/v1/written/{doc}/exports", json={"format": form})
            job = body(asked) or {}
            at = f"/v1/written/{doc}/exports/{job.get('exportId')}"

            def done() -> Any:
                now = body(docs.get(at)) or {}
                return now if now.get("status") not in ("preparing", "checking") else None

            job = (until(done, timeout=90) or job) if job.get("exportId") else job
            got = fs.get(f"{WRITTEN}/{doc}/exports/{job.get('exportId')}/content")
            ok = job.get("status") == "ready" and got.status_code == 200
            said = {"asked": [asked.status_code, asked.text[:200]], "job": job, "fetch": got.status_code}
            check(f"{name}: the {form} file is made and fetched", ok, said)
            return got.content if ok else b""

        def pages(pdf: bytes) -> int:
            return len(re.findall(rb"/Type\s*/Page\b", pdf))

        # S1: an admin loads the two templates into the team; doing it again changes nothing.
        folder = Path(__file__).resolve().parents[4] / "scripts/sample-team/templates"
        names = ("loan-proposal", "monthly-report")
        shipped = {"templates": [json.loads((folder / f"{name}.json").read_text()) for name in names]}
        first = admin.post(f"{TEMPLATES}/import", json=shipped)
        again = admin.post(f"{TEMPLATES}/import", json=shipped)
        one, two = body(first) or {}, body(again) or {}
        if not check(
            "1 an admin loads the team's templates, and a second run adds and changes none",
            first.status_code == 200
            and again.status_code == 200
            and sorted([*one.get("added", []), *one.get("kept", [])]) == [LOAN, REPORT]
            and sorted(two.get("kept", [])) == [LOAN, REPORT]
            and not two.get("added")
            and not two.get("updated"),
            {"first": [first.status_code, first.text[:300]], "again": [again.status_code, again.text[:300]]},
        ):
            return
        refused = fs.post(f"{TEMPLATES}/import", json=shipped)
        check("1 a viewer may not load any", refused.status_code == 403, [refused.status_code, refused.text[:200]])

        # S2: a viewer picks the loan proposal without "Payments and fee" and gets one document, however often it is sent.
        listed = [t.get("id") for t in (body(fs.get(TEMPLATES)) or {}).get("data", [])]
        picked = body(fs.get(f"{TEMPLATES}/{LOAN}")) or {}
        options = picked.get("options") or []
        ticked = [o["id"] for o in options if o.get("on") and o.get("label") != "Payments and fee"]
        asked = {"version": picked.get("version"), "title": title, "options": ticked}
        composed = fs.post(f"{TEMPLATES}/{LOAN}/compose", json=asked)
        check(
            "2 the viewer lists the templates, the loan proposal among them, and composes it without one passage",
            LOAN in listed
            and composed.status_code == 200
            and len(ticked) == len(options) - 1,
            {"listed": listed, "options": [(o.get("label"), o.get("on")) for o in options], "got": composed.text[:300]},
        )
        # The key a repeated press carries; it is neither an address nor a sign-in.
        once: dict[str, Any] = {"headers": {"Idempotency-Key": run.name("press")}}
        made = fs.post(WRITTEN, json=body(composed), **once)
        resent = fs.post(WRITTEN, json=body(composed), **once)
        new = body(made) or {}
        doc = str(new.get("id") or doc)
        said = resent.json()
        second = (said.get("data") or {}).get("id") or ((said.get("error") or {}).get("details") or {}).get("documentId")
        mine = [d.get("id") for d in (body(fs.get(WRITTEN)) or {}).get("data", []) if d.get("title") == title]
        if not check(
            "3 the composed body makes the document, and the same press sent twice makes it once",
            made.status_code == 201 and second == doc and mine == [doc],
            {"made": [made.status_code, made.text[:300]], "resent": [resent.status_code, resent.text[:300]], "listed": mine},
        ):
            return

        # S3: one number says what is left, wherever it is read.
        choices = body(docs.get(f"/v1/written/{doc}/exports")) or {}
        kinds = [i.get("kind") for i in (new.get("toFill") or {}).get("items", [])]
        check(
            "4 a new loan proposal without the payments has 17 things left, the note among them, in the read and before a download",
            left(new) == 17
            and left(read()) == 17
            and left(choices) == 17
            and "missing" not in choices
            and kinds.count("note") == 1,
            {"made": left(new), "read": left(read()), "download list": choices.get("toFill"), "missing": choices.get("missing")},
        )
        facts = save(
            [
                {"op": "setField", "name": "client", "value": "Alder Street Bakery LLC"},
                {"op": "setField", "name": "lender", "value": "Harbor & Pine Bank"},
            ]
        )
        check(
            "5 two facts filled in take two off the number, in the save's answer and the read",
            left(facts) == 15 and left(read()) == 15,
            facts,
        )

        place = next((i for i in (read().get("toFill") or {}).get("items", []) if i.get("kind") == "place"), {})
        words, part = place.get("words"), place.get("pieceId")
        held = next((p for p in read().get("pieces", []) if p.get("id") == part), {})
        as_held = {k: v for k, v in held.items() if k not in ("id", "origin", "sources", "toConfirm")}
        over = json.loads(json.dumps(as_held).replace(json.dumps(words)[1:-1], SECURES))
        # The list of places is sent as it was held: the service judges which of them still stand.
        turn = f"tu_{run.prefix}"
        written = save([{"op": "replace", "id": part, "piece": {**over, "toConfirm": held.get("toConfirm")}}], turnId=turn)
        undone = fs.post(f"{WRITTEN}/{doc}/turns/{turn}/undo", json={"baseRevision": read().get("revision")})
        back = next((p for p in read().get("pieces", []) if p.get("id") == part), {})
        check(
            "6 writing over the first place takes one off, and Undo brings the place back, marked",
            left(written) == 14
            and undone.status_code == 200
            and left(body(undone)) == 15
            and words in (back.get("toConfirm") or []),
            {"place": place, "written": written, "undo": [undone.status_code, undone.text[:300]], "back": back.get("toConfirm")},
        )

        # S4: logos, then the downloads with the note and without it.
        logo = put_in_files(fs, run.name("harbor-and-pine.png"), png(), mime="image/png", purpose="written_picture")
        cover = next((p for p in read().get("pieces", []) if p.get("kind") == "cover"), {})
        kept = {k: v for k, v in cover.items() if k not in ("id", "origin", "sources")}
        picture = {"kind": "image", "fileId": logo, "widthMm": 40, "alt": "Harbor & Pine Bank"}
        with_logos = save(
            [
                {"op": "replace", "id": cover.get("id"), "piece": {**kept, "logoFileId": logo}},
                {"op": "setPage", "page": {"header": {"left": [[picture]]}}},
            ]
        )
        word = download("7 with the note", "docx")
        header, text = inside(word, "word/header"), inside(word, "word/document")
        said_in_header = re.sub(r"<[^>]+>", " ", header)
        check(
            "7 the logos stand on the cover and in the header of the Word file, and the lender's name is gone from the header",
            "refused" not in with_logos
            and "<w:drawing" in header
            and "<w:drawing" in text
            and "Harbor &amp; Pine Bank" not in said_in_header,
            {"save": with_logos, "header": said_in_header[:200]},
        )
        note_at, first_break = text.find("This text is a starting point."), text.find('w:type="page"')
        with_note = pages(download("8 with the note", "pdf"))
        note = next((i for i in (read().get("toFill") or {}).get("items", []) if i.get("kind") == "note"), {})
        gone = save([{"op": "delete", "id": piece} for piece in note.get("pieceIds") or []])
        without_note = pages(download("8 without the note", "pdf"))
        check(
            "8 the note stands on page one under the cover, and the document has six pages with it and without it",
            0 <= note_at and (first_break < 0 or note_at < first_break) and (with_note, without_note) == (6, 6),
            {"pages with the note": with_note, "without": without_note, "note at": note_at, "first break at": first_break},
        )
        check("8 deleting the note takes one off the number", left(gone) == 14 and left(read()) == 14, gone)
        # A document in Deleted can be brought back, so it holds its pictures: the logo comes off for the clean-up.
        logos_off = save(
            [
                {"op": "replace", "id": cover.get("id"), "piece": kept},
                {"op": "setPage", "page": {"header": {"left": []}}},
            ]
        )
        check("8 the logos come off the document again", "refused" not in logos_off, logos_off)

        # S5: the document is the viewer's alone, and another team has no templates until it is seeded.
        others = {who: c.get(f"{WRITTEN}/{doc}").status_code for who, c in (("builder", colleague), ("admin", admin))}
        check(
            "9 a colleague and an admin of the team do not find the viewer's document",
            others == {"builder": 404, "admin": 404},
            others,
        )
        theirs = elsewhere.get(TEMPLATES)
        other = elsewhere.get(f"{TEMPLATES}/{LOAN}")
        put = elsewhere.post(f"{TEMPLATES}/{LOAN}/compose", json={})
        check(
            "10 another team, never seeded, lists no templates and does not find this team's",
            theirs.status_code == 200
            and (body(theirs) or {}).get("data") == []
            and other.status_code == 404
            and put.status_code == 404,
            {"list": [theirs.status_code, theirs.text[:200]], "one": other.status_code, "compose": put.status_code},
        )

        # S8: the admin's own filled-in proposal becomes a template, first refused where the client is still typed.
        client_name, name = f"Oak Clinic {run.prefix}", f"Clinic proposal {run.prefix}"
        started = admin.post(f"{TEMPLATES}/{LOAN}/compose", json={"title": name, "fields": {"client": client_name}})
        own = body(admin.post(WRITTEN, json=body(started))) or {}
        typed_in = {"kind": "text", "text": f"{client_name} has asked us before."}
        edit = {"op": "insert", "after": (own.get("pieces") or [{}])[-1].get("id"), "piece": typed_in}
        sent = {"baseRevision": own.get("revision"), "ops": [edit], "sittingId": run.name("own")}
        added = admin.post(f"{WRITTEN}/{own.get('id')}/edits", json=sent)
        save_as = f"{WRITTEN}/{own.get('id')}/save-as-template"
        typed = admin.post(save_as, json={"name": name})
        error = typed.json().get("error") or {}
        places = (error.get("details") or {}).get("places") or []
        check(
            "19 saving a document in which the client's name is still typed is refused, and says where",
            added.status_code == 200
            and (typed.status_code, error.get("code")) == (422, "literal_values")
            and [(x.get("name"), x.get("words")) for x in places] == [("client", typed_in["text"])],
            {"added": added.status_code, "got": [typed.status_code, typed.text[:300]]},
        )
        last = (body(admin.get(f"{WRITTEN}/{own.get('id')}")) or {}).get("revision")
        ids = (body(added) or {}).get("changed") or [None]
        sent = {"baseRevision": last, "ops": [{"op": "delete", "id": ids[0]}], "sittingId": run.name("own")}
        admin.post(f"{WRITTEN}/{own.get('id')}/edits", json=sent)
        saved = admin.post(save_as, json={"name": name, "description": "For clinics."})
        template = body(saved) or {}
        listing = fs.get(TEMPLATES)
        begun = body(fs.post(f"{TEMPLATES}/{template.get('id')}/compose", json={})) or {}
        asks = {op.get("name"): op.get("value") for op in begun.get("ops", []) if op.get("op") == "setField"}
        source = admin.get(f"{TEMPLATES}/{template.get('id')}/source").text
        check(
            "20 without it the document is a template: a viewer finds it, and the client is asked for with no value",
            saved.status_code == 201
            and name in listing.text
            and asks.get("client") == ""
            and "Oak Clinic" not in source + json.dumps(begun),
            {"saved": [saved.status_code, saved.text[:300]], "asks": asks},
        )
        cleared = [
            admin.delete(f"{TEMPLATES}/{template.get('id')}", params={"version": template.get("version", 0)}).status_code,
            admin.delete(f"{WRITTEN}/{own.get('id')}").status_code,
        ]
        check("20 the template and the document are deleted again", cleared == [200, 200], cleared)


main()
finish()
