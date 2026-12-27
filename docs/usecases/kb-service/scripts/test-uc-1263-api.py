# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1263, api layer: docs/usecases/knowledge/email-with-an-attached-price-list.md. Runs on a local stack as the
builder: a saved email from a builders' merchant, with its trade price list attached as a CSV, is added to a new base.
A question about one item's price must reach the price, and the passage must name the email as its document, not a
separate one. What the run makes carries its own prefix and `scratch()` deletes it at the end. No model is called."""

from __future__ import annotations

import hashlib

import format_files as made
from usecase_harness import check, client, data, finish, person, put_in_files, scratch

NAME = "trade-price-list-march.eml"
EML = "message/rfc822"
ITEM, PRICE = made.PRICES[1]


def main() -> None:
    with scratch() as run, client("files", "builder", run) as fl, client("kb", "builder", run) as k:
        try:
            kb = data(k.post("/v1/knowledge-bases", json={"name": run.name("Supplier prices"), "owner": person("builder")}))["id"]

            # 1 The saved email is taken by Files as a knowledge file (the console's upload: a ticket, the bytes, complete).
            # A refused upload leaves no file id; the ticket is then asked for once more so the check prints Files' own
            # answer.
            body, file_id, refusal = made.price_list_eml(), "", ""
            try:
                file_id = put_in_files(fl, NAME, body, mime=EML)
            except (TypeError, KeyError, SystemExit) as stopped:
                asked = fl.post("/v1/files/uploads", json={"name": NAME, "size": len(body), "mime": EML, "purpose": "knowledge_source", "digest": hashlib.sha256(body).hexdigest()})
                refusal = f"{stopped!r}; the upload ticket answers {asked.status_code} {asked.text[:300]}"
            if not check("1 Files takes the saved email as a knowledge file", bool(file_id), refusal):
                return

            # 2 The email is added to the base, read and listed as one document: the .eml file, titled by its subject.
            added = k.post(f"/v1/knowledge-bases/{kb}/documents", json={"fileIds": [file_id]})
            row = made.settled(k, kb, {NAME}).get(NAME, {}) if added.status_code < 300 else {}
            check("2 the email is indexed and listed by its subject", row.get("status") == "indexed" and row.get("title") == made.SUBJECT, {"add": f"{added.status_code} {added.text[:300]}", "status": row.get("status"), "title": row.get("title"), "error": row.get("error")})

            # 3 A question about one item on the attached list reaches its price. 4 The passage's document is the email:
            # it carries the email's subject as its title and is the .eml the base lists, the base's one document, with
            # no separate prices.csv.
            found = made.search(k, kb, f"{ITEM} unit price")
            priced = [p for p in found if PRICE in p.get("text", "") and ITEM in p.get("text", "")]
            check("3 the plasterboard question reaches 9.75 from the attached price list", bool(priced), made.shown(found))
            listed = sorted(d["path"] for d in data(k.get(f"/v1/knowledge-bases/{kb}/documents"))["data"])
            cited = {(p.get("title"), p.get("itemId")) for p in priced}
            check("4 the passage cites the email, and the base lists no separate prices.csv", bool(cited) and all(title == made.SUBJECT and item == row.get("id") for title, item in cited) and listed == [NAME], {"cited": sorted(map(str, cited)), "listed": listed})

            # 5 The email's own words are found in the same document, so the body and the attachment are one document.
            body_hit = made.search(k, kb, "Orders placed before noon leave the yard the same day")
            check("5 the email's body is found under the same email", any("before noon" in p.get("text", "") and p.get("itemId") == row.get("id") for p in body_hit), made.shown(body_hit))
        finally:
            made.track_sources(k, run)


main()
finish()
