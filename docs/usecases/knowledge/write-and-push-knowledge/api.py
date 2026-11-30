# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-676 typed text and pushed items become cited knowledge, api layer: docs/usecases/knowledge/write-and-push-knowledge/page.md. The knowledge service on the target; no model is called. A source that takes its items from Files refusing a write is a service test (tests/test_written_sources.py)."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from usecase_harness import check, client, data, finish, person, scratch

ESCROW = {
    "name": "escrow-analysis",
    "title": "Escrow analysis",
    "text": "## Shortage\n\nAn escrow shortage is spread over twelve payments.",
}


def search(k: Any, kb_id: str, question: str) -> list[dict[str, Any]]:
    return (data(k.post("/v1/knowledge-bases/search", json={"kbIds": [kb_id], "question": question})) or {}).get(
        "passages"
    ) or []


def gone(files: Any, ids: list[str]) -> list[str]:
    """The files of `ids` Files still holds."""
    return [i for i in ids if files.get(f"/v1/files/{i}").status_code == 200]


def main() -> None:
    made: list[str] = []  # the files the items were read into: the base and its sources go, the files stay
    with scratch() as run, client("files", "builder", run) as files, client("kb", "builder", run) as k:
        kinds = data(k.get("/v1/knowledge/source-kinds")) or []
        check(
            "1 Add source lists typed text and push beside files, each starting with a manual schedule",
            [(x["type"], x["defaults"]["schedule"]["kind"]) for x in kinds if x["group"] == "built_in"]
            == [("file", "manual"), ("text", "manual"), ("push", "manual")],
            kinds,
        )
        base = data(k.post("/v1/knowledge-bases", json={"name": run.name("mortgage-servicing"), "owner": person("builder")}))
        text = data(k.post("/v1/sources", json={"type": "text", "name": "Servicing notes", "kbIds": [base["id"]]}))
        page = data(k.post(f"/v1/sources/{text['id']}/items", json=ESCROW))
        made.append(page["item"]["fileId"])
        check(
            "2 a typed page is stored as a file and indexed at once",
            page["outcome"] == "created" and page["item"]["status"] == "indexed" and page["item"]["fileId"],
            page,
        )
        found = search(k, base["id"], "escrow shortage payments")
        check(
            "3 the agents' search returns the page's section with its version",
            bool(found) and "twelve payments" in found[0]["text"] and found[0]["version"] == "v1",
            found[:1],
        )
        push = data(k.post("/v1/sources", json={"type": "push", "name": "Rate desk feed", "kbIds": [base["id"]]}))
        rate = {
            "name": "rates/fixed-30",
            "title": "Thirty-year fixed",
            "text": "The thirty-year fixed rate is 6.1 percent.",
        }
        first = data(k.post(f"/v1/sources/{push['id']}/items", json=rate))
        made.append(first["item"]["fileId"])
        runs = (data(k.get(f"/v1/sources/{push['id']}/runs")) or {}).get("pagination", {}).get("total")
        again = data(k.post(f"/v1/sources/{push['id']}/items", json=rate))
        runs_after = (data(k.get(f"/v1/sources/{push['id']}/runs")) or {}).get("pagination", {}).get("total")
        check(
            "4 a pushed item sent twice is unchanged the second time and starts no sync",
            (first["outcome"], again["outcome"]) == ("created", "unchanged")
            and again["item"]["id"] == first["item"]["id"]
            and runs == runs_after,
            {"first": first["outcome"], "again": again["outcome"], "runs": [runs, runs_after]},
        )
        moved = data(
            k.post(
                f"/v1/sources/{push['id']}/items", json={**rate, "text": "The thirty-year fixed rate is 5.9 percent."}
            )
        )
        made.append(moved["item"]["fileId"])  # each version of an item is its own file
        found = search(k, base["id"], "thirty-year fixed rate")
        check(
            "5 the same name with new content is its next version, and search quotes the new text",
            moved["outcome"] == "updated"
            and moved["item"]["version"] == "v2"
            and bool(found)
            and "5.9 percent" in found[0]["text"]
            and "6.1" not in " ".join(p["text"] for p in found),
            {"moved": moved["outcome"], "found": [p["text"][:60] for p in found]},
        )
        pdf = (Path(__file__).parents[4] / "services/kb-service/seed/pdfs/retail-product-sheet.pdf").read_bytes()
        sheet = data(
            k.post(
                f"/v1/sources/{push['id']}/items",
                json={
                    "name": "product-sheet.pdf",
                    "content": base64.b64encode(pdf).decode(),
                    "mime": "application/pdf",
                },
            )
        )
        check(
            "6 a pushed PDF is read like an upload and indexed with its pages",
            sheet and sheet["item"]["status"] == "indexed" and sheet["item"].get("pageCount", 0) >= 1,
            sheet,
        )
        # Not added to `made`: Files stores identical bytes once, so this is the demo sheet other records use too.
        address = "https://help.harborpine.example/chequing/questions"
        web = data(
            k.post(
                f"/v1/sources/{push['id']}/items",
                json={
                    "name": "everyday-chequing-questions",
                    "text": "<h1>Everyday chequing</h1><p>A cheque deposited before noon clears the next business day.</p>",
                    "mime": "text/html",
                    "url": address,
                },
            )
        )
        found = search(k, base["id"], "cheque deposited before noon clears")
        check(
            "17 a pushed web page keeps its address: the item is text/html with its url, and search cites the url",
            bool(web)
            and web["item"]["mimeType"] == "text/html"
            and web["item"].get("url") == address
            and bool(found)
            and found[0].get("url") == address,
            {"item": (web or {}).get("item", {}).get("url"), "found": [(p["title"], p.get("url")) for p in found[:2]]},
        )
        made.append(web["item"]["fileId"])
        # The sources and the base go first: a file a source still reads is refused (409).
        run.cleanup(only=k)
        left = gone(files, made)
        check("18 the files the items were read into are listed until the run deletes them", len(left) == len(made), left)
        for file_id in made:
            files.delete(f"/v1/files/{file_id}")
        check("19 and none is left once it has", not gone(files, made), gone(files, made))
    finish()


main()
