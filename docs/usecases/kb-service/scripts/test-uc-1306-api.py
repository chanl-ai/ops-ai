# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1306 add data in four ways, api layer: docs/usecases/knowledge/add-data-in-four-ways.md. Own kb-service with its
files-service and documents-service; no model is called. Each check is what a dialog of Add data source sends and
what its message and the Documents tab then read. The website and app steps need a browser and are in the ui script."""

from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import real_documents as docs
from docx import Document
from openpyxl import Workbook
from pptx import Presentation
from usecase_harness import check, data, finish, kb, put_in_files

OWNER = "maya@harborpine.example"
RUN = str(int(time.time()))[-6:]
FEES = b"# Wire fees\n\nAn outgoing wire costs 25 dollars. An incoming wire is free."


def documents(k: Any, base: str, **params: Any) -> list[dict[str, Any]]:
    return data(k.get(f"/v1/knowledge-bases/{base}/documents", params={"pageSize": 50, **params}))["data"]


def settled(k: Any, base: str, count: int) -> list[dict[str, Any]]:
    """The base's documents once `count` of them are indexed or failed, as the Documents tab shows them."""
    deadline = time.monotonic() + 240
    while True:
        rows = documents(k, base)
        done = [d for d in rows if d["status"] in ("indexed", "failed")]
        if len(done) >= count or time.monotonic() > deadline:
            return rows
        time.sleep(2)


def by_status(rows: list[dict[str, Any]], status: str) -> list[str]:
    return sorted(d["path"] for d in rows if d["status"] == status)


def page_name(title: str) -> str:
    """The name the console stores a page of this title under (components/knowledge/page-title.ts): what its Add page
    dialogs search for before saving and what the source page writes."""
    lib = Path(__file__).resolve().parents[4] / "apps" / "console" / "src" / "components" / "knowledge" / "page-title.ts"
    code = f"import {{ pageName }} from {json.dumps(str(lib))}; console.log(pageName({json.dumps(title)}));"
    return subprocess.run(["node", "--input-type=module", "-e", code], capture_output=True, text=True, timeout=60, check=True).stdout.strip()


def displayed_sample(root: str, source: str) -> dict[str, str]:
    """The address and request a push source's page shows, from the console's code (lib/push-request.ts), for a
    console given the knowledge service's root address."""
    lib = Path(__file__).resolve().parents[4] / "apps" / "console" / "src" / "lib" / "push-request.ts"
    code = f"import {{ knowledgeAddress, pushSample }} from {json.dumps(str(lib))}; console.log(JSON.stringify(pushSample(knowledgeAddress({json.dumps(root)}, undefined), {json.dumps(source)})));"
    out = subprocess.run(["node", "--input-type=module", "-e", code], capture_output=True, text=True, timeout=60, check=True)
    return json.loads(out.stdout)


def saved(doc: Any) -> bytes:
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def word(line: str) -> bytes:
    doc = Document()
    doc.add_heading("Fees", level=1)
    doc.add_paragraph(line)
    return saved(doc)


def sheet(line: str) -> bytes:
    book = Workbook()
    book.active.append(["Rule"])
    book.active.append([line])
    return saved(book)


def deck(line: str) -> bytes:
    slides = Presentation()
    slide = slides.slides.add_slide(slides.slide_layouts[1])
    slide.shapes.title.text = "Fees"
    slide.placeholders[1].text = line
    return saved(slides)


def kinds(run: str) -> dict[str, tuple[bytes, str, str]]:
    """One file per kind the upload form takes text from: name -> (bytes, mime, a word only that file holds)."""
    office = "application/vnd.openxmlformats-officedocument"
    made: dict[str, tuple[bytes, str, str]] = {}
    for suffix, mime in (
        ("md", "text/markdown"),
        ("txt", "text/plain"),
        ("csv", "text/csv"),
        ("html", "text/html"),
        ("docx", f"{office}.wordprocessingml.document"),
        ("xlsx", f"{office}.spreadsheetml.sheet"),
        ("pptx", f"{office}.presentationml.presentation"),
    ):
        word_ = f"kind{suffix}{run}"
        line = f"The {word_} fee is 25 dollars for every outgoing wire."
        body = {
            "md": f"# Fees\n\n{line}".encode(),
            "txt": line.encode(),
            "csv": f"rule,amount\n{line},25\n".encode(),
            "html": f"<html><body><h1>Fees</h1><p>{line}</p></body></html>".encode(),
        }.get(suffix) or {"docx": word, "xlsx": sheet, "pptx": deck}[suffix](line)
        made[f"kind.{suffix}"] = (body, mime, word_)
    return made


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="uc-1306-") as tmp, kb(Path(tmp) / "files") as k:
        base = data(k.post("/v1/knowledge-bases", json={"name": f"Fees {RUN}", "owner": OWNER}))["id"]

        # 2 Upload files: three files in one call; the reply names what it took and the run that reads them.
        files = {
            "fees.md": (FEES, "text/markdown"),
            "limits.pdf": (docs.policy(), "application/pdf"),
            # A PDF that asks for a password cannot be read. A text file named like a PDF is read as the text it is.
            "broken.pdf": (docs.locked_pdf(), "application/pdf"),
        }
        ids = [put_in_files(k.files_url, name, body, mime=mime) for name, (body, mime) in files.items()]
        asked = k.post(f"/v1/knowledge-bases/{base}/documents", json={"fileIds": ids})
        added = data(asked)
        took = sorted(f["name"] for f in added["files"])
        check("2a the reply names the three files it took and their run", asked.status_code in (200, 202) and took == sorted(files), added)
        rows = settled(k, base, 3)
        ready, failed = by_status(rows, "indexed"), by_status(rows, "failed")
        check("2b the Documents tab settles to two ready and broken.pdf failed", (ready, failed) == (["fees.md", "limits.pdf"], ["broken.pdf"]), [(d["path"], d["status"]) for d in rows])
        run = data(k.get(f"/v1/sync-runs/{added['run']['id']}"))
        named = [e.get("itemTitle") for e in run.get("errors") or []]
        check("2c the run counts one failed file and names it", (run["counts"].get("failed"), named) == (1, ["broken.pdf"]), {"counts": run["counts"], "errors": run.get("errors")})

        # 2d-2j One file of each kind the form takes text from, added in one call to a base of their own: each is
        # ready, and the base's search finds the word only that file holds in a passage of that file. (A PDF is 2b.)
        each = kinds(RUN)
        shelf = data(k.post("/v1/knowledge-bases", json={"name": f"Kinds {RUN}", "owner": OWNER}))["id"]
        sent = [put_in_files(k.files_url, name, body, mime=mime) for name, (body, mime, _) in each.items()]
        k.post(f"/v1/knowledge-bases/{shelf}/documents", json={"fileIds": sent}).raise_for_status()
        rows = settled(k, shelf, len(each))
        state = {d["path"]: (d["status"], d.get("error") or d.get("reason")) for d in rows}
        for letter, (name, (_, _, only)) in zip("defghij", each.items(), strict=True):
            hit = data(k.post("/v1/knowledge-bases/search", json={"kbIds": [shelf], "question": only}))
            cited = sorted({p.get("documentTitle") or p.get("title") or p.get("path") for p in hit.get("passages") or [] if only in p.get("text", "")})
            check(f"2{letter} {name} is read: ready, and a search for its own word returns its passage", state.get(name, (None, None))[0] == "indexed" and len(cited) == 1, {"state": state.get(name), "cited": cited})

        # 3 Write a page without a title: refused, nothing saved.
        untitled = k.post(f"/v1/knowledge-bases/{base}/pages", json={"title": "", "text": "Some text."})
        check("3 a page without a title is refused and no document is made", untitled.status_code == 400 and len(documents(k, base)) == 3, untitled.text[:200])

        # 5 Write a page, then one under the same title: the search the dialog asks finds it, and saving replaces it.
        page = {"title": "Cash drawer limits", "text": "A teller drawer holds at most 5,000 dollars."}
        first = k.post(f"/v1/knowledge-bases/{base}/pages", json=page)
        found = [d["title"] for d in documents(k, base, search=page["title"]) if d["title"].lower() == page["title"].lower()]
        check("5a a search for the exact title finds the page before a second one is saved", first.status_code in (201, 202) and found == [page["title"]], found)
        k.post(f"/v1/knowledge-bases/{base}/pages", json={**page, "text": "A teller drawer holds at most 7,500 dollars."}).raise_for_status()
        rows = settled(k, base, 4)
        same = [d for d in rows if d["title"] == page["title"]]
        check("5b after Replace the base has one document of that title", len(same) == 1 and len(rows) == 4, [(d["title"], d["status"]) for d in rows])

        # 5c A title that differs only in a mark is the same page to the service: the dialog's second search, by the
        # name a page of that title is stored under, finds the page, so the person is warned; saving replaces it.
        marked = page["title"] + "!"
        by_title = [d["path"] for d in documents(k, base, search=marked)]
        by_name = [d["path"] for d in documents(k, base, search=page_name(marked)) if d["path"] == page_name(marked) and d.get("docType") == "typed"]
        k.post(f"/v1/knowledge-bases/{base}/pages", json={"title": marked, "text": "A teller drawer holds at most 8,000 dollars."}).raise_for_status()
        rows = settled(k, base, 4)
        check("5c a title with one more mark is found by the page's stored name before saving, and saving it replaces that page", (by_title, len(by_name), len(rows)) == ([], 1, 4), {"byTitle": by_title, "byName": by_name, "rows": [(d["title"], d["path"]) for d in rows]})

        # 5d The source page writes a page into the base's own pages under the same name the base gave it: the page
        # is replaced, never added a second time.
        pages_source = next(d["sourceId"] for d in rows if d["path"] == page_name(page["title"]))
        again = data(k.post(f"/v1/sources/{pages_source}/items", json={"name": page_name(page["title"]), "title": page["title"], "text": "A teller drawer holds at most 9,000 dollars."}))
        rows = settled(k, base, 4)
        check("5d a page of the same title written on the source page replaces the base's page", again.get("outcome") == "updated" and len(rows) == 4, {"outcome": again.get("outcome"), "rows": [(d["title"], d["path"]) for d in rows]})

        # 6 Use an existing source: 25 sources in the team, two of them attached to the base.
        names = [f"uc1306 {RUN} source {n:02d}" for n in range(1, 26)]
        made = [data(k.post("/v1/sources", json={"type": "push", "name": name, "kbIds": [base] if n < 2 else []})) for n, name in enumerate(names)]
        listed = data(k.get("/v1/sources", params={"pageSize": 50, "search": f"uc1306 {RUN}"}))
        attached = [s["name"] for s in listed["data"] if base in s["usedByKbIds"]]
        check("6a the list gives a total and marks the two sources the base already reads", listed["pagination"]["total"] == 25 and sorted(attached) == names[:2], {"total": listed["pagination"]["total"], "attached": attached})
        last = data(k.get("/v1/sources", params={"pageSize": 50, "search": names[24]}))["data"]
        check("6b search finds the 25th source by name", [s["id"] for s in last] == [made[24]["id"]], [s["name"] for s in last])
        k.post(f"/v1/knowledge-bases/{base}/sources", json={"sourceIds": [made[24]["id"]]}).raise_for_status()
        now = data(k.get(f"/v1/sources/{made[24]['id']}"))
        check("6c attaching it makes the base one of those it feeds", base in now["usedByKbIds"], now["usedByKbIds"])

        # 10 Add files on the base's files source: the file is in the base.
        extra = put_in_files(k.files_url, "holidays.md", b"# Branch holidays\n\nBranches close on 1 July.", mime="text/markdown")
        k.post(f"/v1/sources/{added['sourceId']}/files", json={"fileIds": [extra]}).raise_for_status()
        k.post(f"/v1/sources/{added['sourceId']}/sync")
        rows = settled(k, base, 5)
        check("10 a file added on the source page is a document of the base", "holidays.md" in by_status(rows, "indexed"), [(d["path"], d["status"]) for d in rows])

        # 11 Pushed by API: a new source has no run and no items; the sample request makes one document.
        push = data(k.post("/v1/sources", json={"type": "push", "name": f"Rates feed {RUN}", "kbIds": [base]}))
        runs = data(k.get(f"/v1/sources/{push['id']}/runs"))["data"]
        check("11a a new push source waits for items: no run, no items", (runs, push.get("itemsIndexed", 0)) == ([], 0), {"runs": runs, "items": push.get("itemsIndexed")})
        # The request the source page displays, built by the console's own code from the service's root address as
        # the console is given it, then run as a person would paste it.
        shown = displayed_sample(str(k.base_url).rstrip("/"), push["id"])
        # This layer's services sign people in by the development header and hold no API keys, so the one line that
        # carries the key is left out; the address, the team header and the body are sent as displayed.
        key_line = '  -H "Authorization: Bearer $OPS_API_KEY" \\\n'
        pasted = shown["curl"].replace(key_line, "")
        ran = subprocess.run(["bash", "-c", pasted + " -s -o /dev/null -w '%{http_code}'"], env={**os.environ, "OPS_TEAM": "team_ops"}, capture_output=True, text=True, timeout=120, check=False)
        rows = settled(k, base, 6)
        check("11b the sample request as displayed, pasted and run, makes one document", key_line in shown["curl"] and ran.stdout.strip() in ("200", "201", "202") and [d["title"] for d in rows].count("Rates 2027") == 1, {"address": shown["address"], "status": ran.stdout, "stderr": ran.stderr[:200]})

        # 7 Connect an app's last row: Pushed by API is a kind this person may create, and no built-in kind asks for a
        # sign-in. The apps above it come from tools-service, which this layer does not start.
        offered = data(k.get("/v1/knowledge/source-kinds"))
        builtin = {o["type"]: o for o in offered if o.get("group") == "built_in"}
        check("7 Pushed by API is offered as a kind that may be created and asks for no sign-in", "push" in builtin and builtin["push"].get("canCreate") is not False and not builtin["push"].get("needsConnection"), sorted(builtin))

        # 12 New base with broken.pdf and fees.md: the base exists with one document and names the other.
        second = data(k.post("/v1/knowledge-bases", json={"name": f"Fees new {RUN}", "owner": OWNER}))["id"]
        both = k.post(f"/v1/knowledge-bases/{second}/documents", json={"fileIds": [ids[2], ids[0]]})
        rows = settled(k, second, 2)
        check("12a the new base has fees.md ready and names broken.pdf as failed", both.status_code in (200, 202) and (by_status(rows, "indexed"), by_status(rows, "failed")) == (["fees.md"], ["broken.pdf"]), [(d["path"], d["status"]) for d in rows])
        again = k.post(f"/v1/knowledge-bases/{second}/retry-failed")
        rows = settled(k, second, 2)
        check("12b Try again reads only the failed file again and fees.md stays ready", again.status_code in (200, 202) and by_status(rows, "indexed") == ["fees.md"], again.text[:200])

        # 12c New base with 51 files, one more than one request adds: the base is made, the files are refused with a
        # reason the screen can show, and nothing is added in part.
        third = data(k.post("/v1/knowledge-bases", json={"name": f"Fees many {RUN}", "owner": OWNER}))["id"]
        many = k.post(f"/v1/knowledge-bases/{third}/documents", json={"fileIds": [f"file_{n}" for n in range(51)]})
        why = str((many.json().get("error") or {}).get("message") or "")
        check("12c 51 files in one request are refused with a reason and the new base stays, with no document", many.status_code in (400, 422) and bool(why) and k.get(f"/v1/knowledge-bases/{third}").status_code == 200 and documents(k, third) == [], {"status": many.status_code, "why": why[:200]})
    finish()


main()
