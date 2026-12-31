"""`opsai files written` and `opsai files template`: documents, decks and sheets made of pieces, and the team's
templates for them. Each verb calls the `ops.files.written` method of the same job."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any
from uuid import uuid4

from ops_ai import OpsAI

from .common import emit, marked, payload, table, values


def add_written(sub: Any, common: list[argparse.ArgumentParser]) -> None:
    group = sub.add_parser("written", help="documents, decks and sheets: list, show, create, edit, download, delete")
    verbs = group.add_subparsers(dest="written_verb", required=True)

    def verb(name: str, text: str, *positional: str) -> argparse.ArgumentParser:
        found = verbs.add_parser(name, parents=common, help=text)
        for each in positional:
            found.add_argument(each)
        return found

    listing = verb("list", "the team's documents, the last written first")
    listing.add_argument("--search")
    listing.add_argument("--kind", action="append", choices=["document", "deck", "sheet"])
    listing.add_argument("--deleted", action="store_true", help="those in Deleted")
    verb("show", "one document with its pieces and what is left to fill in", "document")
    create = verb("create", "a new document", "title")
    create.add_argument("--kind", default="document", choices=["document", "deck", "sheet"])
    create.add_argument("--pieces", help="the pieces as JSON or YAML, a file of them, or - for standard input")
    create.add_argument("--key", help="a repeat with the same key answers the same document")
    made = verb("from-template", "a new document from a template", "template")
    made.add_argument("--title")
    made.add_argument("--field", action="append", metavar="NAME=VALUE", help="a fact to fill in")
    made.add_argument(
        "--option", action="append", metavar="ID", help="the sections to include; the template's when left out"
    )
    made.add_argument("--key", help="a repeat with the same key answers the same document")
    edit = verb("edit", "apply edits, all or none", "document")
    edit.add_argument("ops", help="the edits as JSON or YAML, a file of them, or - for standard input")
    edit.add_argument("--base-revision", type=int, help="the revision the edits were made against (the newest)")
    edit.add_argument("--turn", help="a name `undo` takes back")
    undo = verb("undo", "take back the edits of one turn", "document", "turn")
    undo.add_argument("--base-revision", type=int)
    verb("delete", "put it in Deleted", "document")
    verb("undelete", "bring it back from Deleted", "document")
    saved = verb("save-as-template", "keep it as a template, its facts emptied", "document", "name")
    saved.add_argument("--description")
    saved.add_argument("--confirm", action="store_true", help="save it though a fact is still typed in the text")
    verb("exports", "the formats, the downloads made and what is left to fill in", "document")
    down = verb("download", "make a file and save it", "document")
    down.add_argument("--format", default="docx", choices=["docx", "pdf", "pptx", "xlsx"])
    down.add_argument("--out", required=True, help="where to save it")
    down.add_argument("--wait", type=float, default=90, help="seconds to wait for the file to be made")

    templates = sub.add_parser("template", help="templates: list, show, load, delete")
    tverbs = templates.add_subparsers(dest="template_verb", required=True)
    found = tverbs.add_parser("list", parents=common, help="the team's templates")
    found.add_argument("--search")
    tverbs.add_parser("show", parents=common, help="one template and its sections").add_argument("template")
    load = tverbs.add_parser("load", parents=common, help="add templates that travel as files")
    load.add_argument("files", nargs="+", help="one template to a JSON or YAML file")
    gone = tverbs.add_parser("delete", parents=common, help="delete a template, for good")
    gone.add_argument("template")
    gone.add_argument("--version", type=int)


def run_written(ns: Any, ops: OpsAI) -> int:
    if ns.verb == "template":
        return _template(ns, ops)
    written = ops.files.written
    verb = ns.written_verb
    if verb == "list":
        rows = written.list(search=ns.search, kind=ns.kind, deleted=True if ns.deleted else None)
        return table(ns, rows, "id", "kind", "title", "updatedAt")
    if verb == "show":
        return emit(ns, written.get(ns.document))
    if verb == "create":
        pieces: Any = payload(ns.pieces) if ns.pieces else []
        return emit(ns, written.create(marked(ns, ns.title), kind=ns.kind, pieces=pieces, idempotency_key=ns.key))
    if verb == "from-template":
        choices: dict[str, Any] = {"fields": values(ns.field)}
        if ns.title:
            choices["title"] = marked(ns, ns.title)
        if ns.option is not None:
            choices["options"] = ns.option
        return emit(ns, written.from_template(ns.template, idempotency_key=ns.key, **choices))
    if verb == "edit":
        base = ns.base_revision if ns.base_revision is not None else written.get(ns.document)["revision"]
        # An edit names a turn or a sitting of typing; one command is a sitting of its own.
        turn = {"turnId": ns.turn} if ns.turn else {"sittingId": f"cli_{uuid4().hex}"}
        return emit(ns, written.edit(ns.document, payload(ns.ops), base_revision=base, **turn))
    if verb == "undo":
        base = ns.base_revision if ns.base_revision is not None else written.get(ns.document)["revision"]
        return emit(ns, written.undo(ns.document, ns.turn, base_revision=base))
    if verb == "delete":
        written.delete(ns.document)
        return emit(ns, {"deleted": ns.document})
    if verb == "undelete":
        return emit(ns, written.undelete(ns.document))
    if verb == "save-as-template":
        saved = written.save_as_template(ns.document, ns.name, description=ns.description, confirm=ns.confirm)
        return emit(ns, saved)
    if verb == "exports":
        return emit(ns, written.exports(ns.document))
    made = written.export(ns.document, ns.format, wait=ns.wait)
    if made["status"] != "ready":
        raise ValueError(f"the {ns.format} file is not ready: {made['status']}; download it again")
    content = written.download(ns.document, made["exportId"])
    Path(ns.out).write_bytes(content)
    return emit(ns, {**made, "out": ns.out, "bytes": len(content)}, text=f"wrote {ns.out}")


def _template(ns: Any, ops: OpsAI) -> int:
    templates = ops.files.written.templates
    if ns.template_verb == "list":
        return table(ns, templates.list(search=ns.search), "id", "kind", "name", "version")
    if ns.template_verb == "show":
        return emit(ns, templates.get(ns.template))
    if ns.template_verb == "load":
        return emit(ns, templates.load([payload(f) for f in ns.files]))
    templates.delete(ns.template, version=ns.version)
    return emit(ns, {"deleted": ns.template})
