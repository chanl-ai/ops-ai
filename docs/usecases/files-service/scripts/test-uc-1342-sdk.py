# The use case runner puts docs/usecases/lib on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1342 start a document from a template, sdk layer: docs/usecases/files-service/start-a-document-from-a-template.md.
The steps of the api layer through the Python SDK's `ops.files.written`, on a running local stack (`make up`,
`OPS_PORT_OFFSET` for a lane) with its converter. No model is called."""

from __future__ import annotations

import json
import sys
from contextlib import suppress
from typing import Any

from usecase_harness import ROOT, check, finish, role_accounts, run_prefix
from written_files import (
    LOAN,
    REPORT,
    header_lost_the_name,
    left,
    note_on_page_one,
    pages,
    png,
    starters,
    with_logos,
    written_over,
)

sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
import api_as  # noqa: E402
from ops_ai import OpsAI  # noqa: E402
from ops_ai.errors import OpsError  # noqa: E402

URLS = api_as.addresses("local")


def signed_in(email: str, password: str, team: str | None) -> OpsAI:
    return OpsAI.sign_in(email, password, base_url=URLS["platform"], services=URLS, team=team)


def person(role: str) -> OpsAI:
    email, password = api_as.credentials("local", role)
    return signed_in(email, password, api_as.token("local", role, URLS).get("team"))


def refusal(call: Any) -> tuple[int, str, Any]:
    """The status, code and details a call was refused with; status 0 when it was not."""
    try:
        call()
    except OpsError as e:
        return e.status, e.code, e.details
    return 0, "", None


def main() -> None:
    run = run_prefix()
    other = role_accounts().dev_account("admin", 2)
    with (
        person("admin") as admin,
        person("viewer") as ops,
        person("builder") as colleague,
        signed_in(other.email, "northfield-demo", other.team) as elsewhere,
    ):
        written, templates = ops.files.written, ops.files.written.templates
        title = f"Loan proposal for Alder Street Bakery {run}"
        made: list[tuple[OpsAI, str]] = []

        # S1: an admin loads the two templates into the team; doing it again changes nothing.
        one = admin.files.written.templates.load(starters())
        two = admin.files.written.templates.load(starters())
        check(
            "1 an admin loads the team's templates, and a second run adds and changes none",
            sorted([*one["added"], *one["kept"]]) == [LOAN, REPORT]
            and sorted(two["kept"]) == [LOAN, REPORT]
            and not two["added"] + two["updated"],
            {"first": one, "again": two},
        )
        status = refusal(lambda: templates.load(starters()))[0]
        check("1 a viewer may not load any", status == 403, status)

        try:
            # S2: the loan proposal without "Payments and fee", made once however often the press is sent.
            picked = templates.get(LOAN)
            options = picked.get("options") or []
            ticked = [o["id"] for o in options if o.get("on") and o.get("label") != "Payments and fee"]
            choices: dict[str, Any] = {"version": picked["version"], "title": title, "options": ticked}
            check(
                "2 the viewer lists the templates, the loan proposal among them, and leaves one passage out",
                LOAN in [t["id"] for t in templates.list()] and len(ticked) == len(options) - 1,
                [(o.get("label"), o.get("on")) for o in options],
            )
            press = f"{run}-press"
            new = written.from_template(LOAN, idempotency_key=press, **choices)
            doc = new["id"]
            made.append((ops, doc))
            _, _, details = refusal(lambda: written.from_template(LOAN, idempotency_key=press, **choices))
            mine = [d["id"] for d in written.list(search=title)]
            check(
                "3 the template makes the document, and the same press sent twice makes it once",
                mine == [doc] and (details or {}).get("documentId", doc) == doc,
                {"listed": mine, "again": details},
            )

            def read() -> dict[str, Any]:
                return written.get(doc)

            def save(ops_: list[dict[str, Any]], **writer: str) -> dict[str, Any]:
                by = writer or {"sittingId": f"{run}-sitting"}
                return written.edit(doc, ops_, base_revision=read()["revision"], **by)

            def download(document: str, form: str) -> bytes:
                job = written.export(document, form, wait=90)
                ok = job["status"] == "ready"
                check(f"{form}: the file is made", ok, job)
                return written.download(document, job["exportId"]) if ok else b""

            # S3: one number says what is left, wherever it is read.
            kinds = [i.get("kind") for i in (new.get("toFill") or {}).get("items", [])]
            counts = (left(new), left(read()), left(written.exports(doc)))
            check(
                "4 a new loan proposal without the payments has 17 things left, the note among them, everywhere",
                counts == (17, 17, 17) and kinds.count("note") == 1,
                counts,
            )
            facts = save(
                [
                    {"op": "setField", "name": "client", "value": "Alder Street Bakery LLC"},
                    {"op": "setField", "name": "lender", "value": "Harbor & Pine Bank"},
                ]
            )
            check("5 two facts filled in take two off the number", (left(facts), left(read())) == (15, 15), facts)

            place = next(i for i in read()["toFill"]["items"] if i.get("kind") == "place")
            words, part = place["words"], place["pieceId"]
            turn = f"tu_{run}"
            over = save([written_over(read(), words, part)], turnId=turn)
            undone = written.undo(doc, turn, base_revision=read()["revision"])
            back = next(p for p in read()["pieces"] if p["id"] == part)
            check(
                "6 writing over the first place takes one off, and Undo brings the place back, marked",
                (left(over), left(undone)) == (14, 15) and words in (back.get("toConfirm") or []),
                {"place": place, "over": left(over), "undo": left(undone), "back": back.get("toConfirm")},
            )

            # S4: logos, then the downloads with the note and without it.
            logo = ops.upload(f"{run}-harbor-and-pine.png", png(), mime="image/png", purpose="written_picture")["id"]
            cover = next(p for p in read()["pieces"] if p.get("kind") == "cover")
            logos_on, logos_off = with_logos(cover, logo)
            save(logos_on)
            word = download(doc, "docx")
            check("7 the logos are on the cover and in the header, and the lender's name left the header",
                  header_lost_the_name(word))  # fmt: skip
            with_note = pages(download(doc, "pdf"))
            note = next(i for i in read()["toFill"]["items"] if i.get("kind") == "note")
            gone = save([{"op": "delete", "id": piece} for piece in note.get("pieceIds") or []])
            without_note = pages(download(doc, "pdf"))
            check(
                "8 the note stands on page one, and the document has six pages with it and without it",
                note_on_page_one(word) and (with_note, without_note) == (6, 6),
                (with_note, without_note),
            )
            check("8 deleting the note takes one off the number", (left(gone), left(read())) == (14, 14), gone)
            # A document in Deleted can be brought back, so it holds its pictures: the logo comes off for the clean-up.
            save(logos_off)
            with suppress(OpsError):
                ops.raw.files.files_delete(logo)

            # S5: the document is the viewer's alone, and another team has no templates until it is seeded.
            others = [refusal(lambda c=c: c.files.written.get(doc))[0] for c in (colleague, admin)]
            check("9 a colleague and an admin of the team do not find the viewer's document", others == [404, 404], others)
            theirs = elsewhere.files.written.templates
            seen = (theirs.list(), refusal(lambda: theirs.get(LOAN))[0], refusal(lambda: theirs.compose(LOAN))[0])
            check("10 another team, never seeded, lists no templates and does not find this team's",
                  seen == ([], 404, 404), seen)  # fmt: skip

            written.delete(doc)
            deleted = [d["id"] for d in written.list(search=title, deleted=True)]
            brought = written.undelete(doc)
            check(
                "27 a deleted document is listed in Deleted and is brought back",
                deleted == [doc] and [d["id"] for d in written.list(search=title)] == [doc],
                {"deleted": deleted, "back": brought},
            )

            # S8: the admin's own filled-in proposal becomes a template, first refused where the client is still typed.
            theirs_ = admin.files.written
            client_name, name = f"Oak Clinic {run}", f"Clinic proposal {run}"
            own = theirs_.from_template(LOAN, title=name, fields={"client": client_name})
            made.append((admin, own["id"]))
            typed_in = {"kind": "text", "text": f"{client_name} has asked us before."}
            insert = {"op": "insert", "after": own["pieces"][-1]["id"], "piece": typed_in}
            added = theirs_.edit(own["id"], [insert], base_revision=own["revision"], sittingId=f"{run}-own")
            status, code, details = refusal(lambda: theirs_.save_as_template(own["id"], name))
            places = (details or {}).get("places") or []
            check(
                "19 saving a document in which the client's name is still typed is refused, and says where",
                (status, code) == (422, "literal_values")
                and [(x.get("name"), x.get("words")) for x in places] == [("client", typed_in["text"])],
                (status, code, details),
            )
            last = theirs_.get(own["id"])["revision"]
            remove = {"op": "delete", "id": (added.get("changed") or [None])[0]}
            theirs_.edit(own["id"], [remove], base_revision=last, sittingId=f"{run}-own")
            template = theirs_.save_as_template(own["id"], name, description="For clinics.")
            try:
                listed = [t["name"] for t in templates.list()]
                begun = templates.compose(template["id"])
                asks = {o.get("name"): o.get("value") for o in begun["ops"] if o.get("op") == "setField"}
                source = json.dumps(admin.raw.files.files_get_template_source(template["id"]))
                check(
                    "20 without it the document is a template: a viewer finds it, and the client is asked for",
                    name in listed and asks.get("client") == "" and "Oak Clinic" not in source + json.dumps(begun),
                    {"listed": listed, "asks": asks},
                )
            finally:
                theirs_.templates.delete(template["id"], version=template["version"])
        finally:
            for owner, document in made:
                with suppress(OpsError):
                    owner.files.written.delete(document)


main()
finish()
