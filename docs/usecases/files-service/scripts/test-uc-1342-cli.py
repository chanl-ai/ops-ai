# The use case runner puts docs/usecases/lib on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1342 start a document from a template, cli layer: docs/usecases/files-service/start-a-document-from-a-template.md.
The steps of the api layer through `opsai files written` and `opsai files template`, each person signed in with `--as`
on a running local stack (`make up`, `OPS_PORT_OFFSET` for a lane) with its converter. No model is called."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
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

sys.path.insert(0, str(ROOT / "scripts"))
import api_as  # noqa: E402


def environment(folder: Path) -> dict[str, str]:
    """This stack's ports, and a place of the run's own for the sign-ins the command keeps."""
    urls = api_as.addresses("local")
    ports = {f"OPS_{name.upper()}_PORT": url.rsplit(":", 1)[1] for name, url in urls.items()}
    return {**os.environ, **ports, "OPS_API_TOKENS": str(folder / "tokens")}


def main(folder: Path) -> None:
    env, run = environment(folder), run_prefix()

    def cli(who: str, *args: str, stdin: Any = None) -> tuple[int, Any, str]:
        done = subprocess.run(
            ["uv", "run", "--quiet", "opsai", "files", *args, "--as", who, "--json"],
            cwd=ROOT, env=env, input=None if stdin is None else json.dumps(stdin),
            capture_output=True, text=True, timeout=180, check=False,
        )  # fmt: skip
        try:
            out = json.loads(done.stdout)
        except ValueError:
            out = done.stdout[-400:]
        return done.returncode, out, done.stderr.strip()[-400:]

    def ok(who: str, *args: str, stdin: Any = None) -> Any:
        code, out, err = cli(who, *args, stdin=stdin)
        if code:
            raise SystemExit(f"FAIL opsai files {' '.join(args[:3])} --as {who} exited {code}: {err}")
        return out

    def refused(who: str, *args: str) -> str:
        """What the command printed when it was refused; empty when it was not."""
        code, _, err = cli(who, *args)
        return err if code else ""

    other = role_accounts().dev_account("admin", 2).email
    files = []
    for template in starters():
        path = folder / f"{template['id']}.json"
        path.write_text(json.dumps(template))
        files.append(str(path))
    title = f"Loan proposal for Alder Street Bakery {run}"
    made: list[tuple[str, str]] = []

    # S1: an admin loads the two templates into the team; doing it again changes nothing.
    one = ok("admin", "template", "load", *files)
    two = ok("admin", "template", "load", *files)
    check(
        "1 an admin loads the team's templates, and a second run adds and changes none",
        sorted([*one["added"], *one["kept"]]) == [LOAN, REPORT]
        and sorted(two["kept"]) == [LOAN, REPORT]
        and not two["added"] + two["updated"],
        {"first": one, "again": two},
    )
    denied = refused("viewer", "template", "load", *files)
    check("1 a viewer may not load any", bool(denied), denied)

    try:
        # S2: the loan proposal without "Payments and fee", made once however often the command is run.
        picked = ok("viewer", "template", "show", LOAN)
        options = picked.get("options") or []
        ticked = [o["id"] for o in options if o.get("on") and o.get("label") != "Payments and fee"]
        listed = [t["id"] for t in ok("viewer", "template", "list")]
        check(
            "2 the viewer lists the templates, the loan proposal among them, and leaves one passage out",
            LOAN in listed and len(ticked) == len(options) - 1,
            [(o.get("label"), o.get("on")) for o in options],
        )
        chosen = [part for each in ticked for part in ("--option", each)]
        press = ["written", "from-template", LOAN, "--title", title, *chosen, "--key", f"{run}-press"]
        new = ok("viewer", *press)
        doc = new["id"]
        made.append(("viewer", doc))
        again = cli("viewer", *press)

        def mine(*more: str) -> list[str]:
            return [d["id"] for d in ok("viewer", "written", "list", "--search", title, *more)]

        check(
            "3 the template makes the document, and the same command run twice makes it once",
            mine() == [doc],
            {"listed": mine(), "again": again},
        )

        def read() -> dict[str, Any]:
            return ok("viewer", "written", "show", doc)

        def save(ops: list[dict[str, Any]], *more: str) -> dict[str, Any]:
            return ok("viewer", "written", "edit", doc, "-", *more, stdin=ops)

        def download(form: str) -> bytes:
            to = folder / f"proposal.{form}"
            code, out, err = cli("viewer", "written", "download", doc, "--format", form, "--out", str(to))
            check(f"{form}: the file is made and saved", code == 0 and to.is_file(), (out, err))
            content = to.read_bytes() if to.is_file() else b""
            to.unlink(missing_ok=True)
            return content

        # S3: one number says what is left, wherever it is read.
        kinds = [i.get("kind") for i in (new.get("toFill") or {}).get("items", [])]
        counts = (left(new), left(read()), left(ok("viewer", "written", "exports", doc)))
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
        over = save([written_over(read(), words, part)], "--turn", turn)
        undone = ok("viewer", "written", "undo", doc, turn)
        back = next(p for p in read()["pieces"] if p["id"] == part)
        check(
            "6 writing over the first place takes one off, and undo brings the place back, marked",
            (left(over), left(undone)) == (14, 15) and words in (back.get("toConfirm") or []),
            {"place": place, "over": left(over), "undo": left(undone), "back": back.get("toConfirm")},
        )

        # S4: logos, then the downloads with the note and without it.
        picture = folder / f"{run}-harbor-and-pine.png"
        picture.write_bytes(png())
        logo = ok("viewer", "upload", str(picture), "--purpose", "written_picture")["id"]
        cover = next(p for p in read()["pieces"] if p.get("kind") == "cover")
        logos_on, logos_off = with_logos(cover, logo)
        save(logos_on)
        word = download("docx")
        check("7 the logos are on the cover and in the header, and the lender's name left the header",
              header_lost_the_name(word))  # fmt: skip
        with_note = pages(download("pdf"))
        note = next(i for i in read()["toFill"]["items"] if i.get("kind") == "note")
        gone = save([{"op": "delete", "id": piece} for piece in note.get("pieceIds") or []])
        without_note = pages(download("pdf"))
        check(
            "8 the note stands on page one, and the document has six pages with it and without it",
            note_on_page_one(word) and (with_note, without_note) == (6, 6),
            (with_note, without_note),
        )
        check("8 deleting the note takes one off the number", (left(gone), left(read())) == (14, 14), gone)
        # A document in Deleted can be brought back, so it holds its pictures: the logo comes off for the clean-up.
        save(logos_off)

        # S5: the document is the viewer's alone, and another team has no templates until it is seeded.
        others = [refused(who, "written", "show", doc) for who in ("builder", "admin")]
        check("9 a colleague and an admin of the team do not find the viewer's document", all(others), others)
        theirs = (ok(other, "template", "list"), refused(other, "template", "show", LOAN),
                  refused(other, "written", "from-template", LOAN))  # fmt: skip
        check("10 another team, never seeded, lists no templates and does not find this team's",
              theirs[0] == [] and all(theirs[1:]), theirs)  # fmt: skip

        ok("viewer", "written", "delete", doc)
        deleted = mine("--deleted")
        ok("viewer", "written", "undelete", doc)
        check("27 a deleted document is listed in Deleted and is brought back", deleted == [doc] and mine() == [doc],
              {"deleted": deleted})  # fmt: skip

        # S8: the admin's own filled-in proposal becomes a template, first refused where the client is still typed.
        client_name, name = f"Oak Clinic {run}", f"Clinic proposal {run}"
        own = ok("admin", "written", "from-template", LOAN, "--title", name, "--field", f"client={client_name}")
        made.append(("admin", own["id"]))
        typed_in = {"kind": "text", "text": f"{client_name} has asked us before."}
        insert = {"op": "insert", "after": own["pieces"][-1]["id"], "piece": typed_in}
        added = ok("admin", "written", "edit", own["id"], "-", stdin=[insert])
        typed = refused("admin", "written", "save-as-template", own["id"], name)
        check("19 saving a document in which the client's name is still typed is refused",
              "literal_values" in typed, typed)  # fmt: skip
        remove = {"op": "delete", "id": (added.get("changed") or [None])[0]}
        ok("admin", "written", "edit", own["id"], "-", stdin=[remove])
        template = ok("admin", "written", "save-as-template", own["id"], name, "--description", "For clinics.")
        try:
            names = [t["name"] for t in ok("viewer", "template", "list")]
            begun = ok("viewer", "written", "from-template", template["id"])
            made.append(("viewer", begun["id"]))
            open_facts = [i for i in (begun.get("toFill") or {}).get("items", []) if i.get("name") == "client"]
            check(
                "20 without it the document is a template: a viewer finds it, and the client is asked for",
                name in names and bool(open_facts) and "Oak Clinic" not in json.dumps(begun["pieces"]),
                {"names": names, "toFill": begun.get("toFill")},
            )
        finally:
            ok("admin", "template", "delete", template["id"], "--version", str(template["version"]))
    finally:
        for who, document in made:
            cli(who, "written", "delete", document)


with tempfile.TemporaryDirectory() as tmp:
    main(Path(tmp))
finish()
