"""`opsai kb`: knowledge bases as the Knowledge pages show them. Bases and their documents, sources and their items,
adding a file or a written page, syncing, the playground's question, and the changes waiting on review."""

from __future__ import annotations

import argparse
import mimetypes
import time
from pathlib import Path
from typing import Any

from ops_ai import OpsAI
from ops_ai._transport import every_page

from .common import client, emit, marked, parser, refuse, short, table, verb_options

PURPOSE = "knowledge_source"


def main(argv: list[str]) -> int:
    ap = parser("opsai kb", "Knowledge bases, sources, items, search and changes.")
    sub = ap.add_subparsers(dest="verb", required=True)
    common = [verb_options()]
    sub.add_parser("bases", parents=common, help="the knowledge bases").add_argument("--search")
    sub.add_parser("show", parents=common, help="one knowledge base").add_argument("kb")
    docs = sub.add_parser("documents", parents=common, help="a knowledge base's documents")
    docs.add_argument("kb")
    docs.add_argument("--search")
    sub.add_parser("sources", parents=common, help="the sources").add_argument("--search")
    source = sub.add_parser("source", parents=common, help="one source, or `source retry-failed <id>`")
    source.add_argument("source", help="its id, or retry-failed")
    source.add_argument("of", nargs="?", help="with retry-failed: the source whose failed documents are read again")
    source.add_argument("--wait", action="store_true", help="with retry-failed: wait until the run has ended")
    items = sub.add_parser("items", parents=common, help="a source's items")
    items.add_argument("source")
    items.add_argument("--search")
    text = sub.add_parser("text", parents=common, help="what was read from an item's file, by section")
    text.add_argument("item")
    text.add_argument("--page", type=int, help="only this page of a paged file (default: every page)")
    card = sub.add_parser("card", parents=common, help="what a document is and the claims it makes, each with its page")
    card.add_argument("item")
    create = sub.add_parser("create", parents=common, help="a knowledge base")
    create.add_argument("name")
    create.add_argument("--owner", help="the person who answers for it")
    add_source = sub.add_parser("add-source", parents=common, help="a source feeding knowledge bases")
    add_source.add_argument("name")
    add_source.add_argument("--kb", action="append", required=True, help="a knowledge base id; repeat for several")
    add_source.add_argument("--type", help="the source type; push (the default) takes items from `opsai kb push`")
    add_source.add_argument("--plugin", help="a plugin's source, e.g. opsai.sharepoint; the type is then tool")
    add_source.add_argument("--source", help="which of the plugin's sources, e.g. files")
    add_source.add_argument(
        "--value", action="append", default=[], metavar="NAME=ID[,ID]", help="what was picked for a picker; repeat"
    )
    add_source.add_argument("--access", help="who reads its documents; team (the default) is the only value")
    scopes = sub.add_parser("scopes", parents=common, help="what a plugin source's picker lists, as Add source shows")
    scopes.add_argument("--plugin", required=True)
    scopes.add_argument("--source", required=True)
    scopes.add_argument("--query", help="the text typed into the picker")
    scopes.add_argument("--parent", help="list what this picked value holds, e.g. a site's libraries")
    delete = sub.add_parser("delete", parents=common, help="retire a knowledge base")
    delete.add_argument("kb")
    delete_doc = sub.add_parser(
        "delete-document", parents=common, help="delete one document from its source; no base it feeds cites it again"
    )
    delete_doc.add_argument("item", help="the document's id, as `opsai kb documents` lists it")
    doc = sub.add_parser("doc", help="whether a document can be trusted")
    acts = doc.add_subparsers(dest="act", required=True)
    verify = acts.add_parser("verify", parents=common, help="say the document is right, until its review date")
    verify.add_argument("item")
    verify.add_argument("--until", help="the review date, YYYY-MM-DD (default: the base's review period)")
    flag = acts.add_parser("flag", parents=common, help="say the document is wrong; its owner is told")
    flag.add_argument("item")
    flag.add_argument("--kind", choices=["outdated", "check"], default="check")
    flag.add_argument("--note", default="")
    for act, says in (("retire", "take a document out of search and answers"), ("restore", "bring it back")):
        acts.add_parser(act, parents=common, help=says).add_argument("item")
    bulk = sub.add_parser("bulk", parents=common, help="one action on many documents, with a result for each")
    bulk.add_argument("action", choices=["verify", "owner", "review", "retire", "restore"])
    bulk.add_argument("items", nargs="+", help="document ids")
    bulk.add_argument("--owner", help="for owner: who the documents go to")
    bulk.add_argument("--review-due", help="for review: the date, YYYY-MM-DD")
    bulk.add_argument("--until", help="for verify: the review date, YYYY-MM-DD")
    set_ = sub.add_parser("set", parents=common, help="a base's retrieval settings, as its Retrieval tab sets them")
    set_.add_argument("kb")
    set_.add_argument("--rerank", choices=["on", "off"])
    set_.add_argument("--query-model", help="the model alias rerank and rewrite call")
    set_.add_argument("--rewrite", help="the query rewrite mode, e.g. rewrite; none turns it off")
    set_.add_argument("--rewrite-instructions")
    push = sub.add_parser("push", parents=common, help="put one item into a push source; the same item is unchanged")
    push.add_argument("source")
    push.add_argument("--name", required=True, help="the item's name in the source, e.g. fees/overdraft")
    push.add_argument("--title", required=True)
    push.add_argument("--text", required=True, help="the item's text, or @file to read it from a file")
    add_file = sub.add_parser("add-file", parents=common, help="upload files into a knowledge base and sync them")
    add_file.add_argument("kb")
    add_file.add_argument(
        "paths", nargs="*", help="files or folders on disk, each file uploaded first; a folder's files keep their paths"
    )
    add_file.add_argument("--file-id", action="append", default=[], help="a file already in Files; repeat")
    add_file.add_argument("--wait", action="store_true", help="wait until the files are read, not only queued")
    add_text = sub.add_parser("add-text", parents=common, help="a written page; the same title saves a new version")
    add_text.add_argument("kb")
    add_text.add_argument("--title", required=True)
    add_text.add_argument("--text", required=True, help="the page's text, or @file to read it from a file")
    sync = sub.add_parser("sync", parents=common, help="sync a source, or every source of a knowledge base")
    sync.add_argument("target", help="a source id (src_...) or a knowledge base id")
    sync.add_argument("--full", action="store_true", help="read every item again, not only what changed")
    sync.add_argument("--wait", action="store_true", help="wait until every run it queued has ended")
    search = sub.add_parser("search", parents=common, help="ask a knowledge base, as its Playground tab does")
    search.add_argument("kb")
    search.add_argument("question")
    search.add_argument("--kb", dest="also", action="append", default=[], help="search this base too; repeat")
    unanswered = sub.add_parser("unanswered", help="questions a base could not answer, or answered wrongly")
    asked = unanswered.add_subparsers(dest="act", required=True)
    listed = asked.add_parser("list", parents=common, help="a base's questions, the latest asked first")
    listed.add_argument("kb")
    listed.add_argument("--status", action="append", choices=["open", "solved", "discarded"])
    listed.add_argument("--search")
    assign = asked.add_parser("assign", parents=common, help="say who works a question")
    assign.add_argument("question")
    assign.add_argument("assignee", help="their email; an empty string unassigns")
    solve = asked.add_parser("solve", parents=common, help="mark a question solved")
    solve.add_argument("question")
    solve.add_argument("--item", help="the document that fixed it")
    changes = sub.add_parser("changes", parents=common, help="knowledge changes waiting on review")
    changes.add_argument("--kb")
    changes.add_argument("--view")
    sub.add_parser("change", parents=common, help="one knowledge change").add_argument("change")
    ns = ap.parse_args(argv)
    try:
        return _dispatch(ns, client(ns))
    except Exception as exc:
        return refuse(exc)


def _dispatch(ns: argparse.Namespace, ops: OpsAI) -> int:
    kb = ops.raw.kb
    if ns.verb == "bases":
        rows = every_page(kb.knowledge_bases_list, search=ns.search)
        return table(ns, rows, "id", "name", "owner", "description")
    if ns.verb == "show":
        return emit(ns, kb.knowledge_bases_get(ns.kb))
    if ns.verb == "documents":
        rows = every_page(lambda **q: kb.knowledge_bases_list_documents(ns.kb, **q), search=ns.search)
        return table(ns, rows, "id", "title", "status", "sourceName")
    if ns.verb == "sources":
        return table(ns, every_page(kb.sources_list, search=ns.search), "id", "type", "name", "status")
    if ns.verb == "source":
        if ns.source == "retry-failed" and ns.of:
            run = kb.sources_sync(ns.of, {"retry": True})
            return emit(ns, _ended(kb, run) if ns.wait else run)
        if ns.of or ns.wait or ns.source == "retry-failed":
            return refuse(ValueError("give a source id, or retry-failed and a source id"))
        return emit(ns, kb.sources_get(ns.source))
    if ns.verb == "items":
        rows = every_page(lambda **q: kb.sources_list_items(ns.source, **q), search=ns.search)
        return table(ns, rows, "id", "title", "status", "mime")
    if ns.verb == "text":
        found = dict(ops.knowledge.text(ns.item, page=ns.page))
        if ns.page is None and found.get("paged"):
            # The service answers one page at a time; the command reads the whole file unless one page is asked for.
            rest = [ops.knowledge.text(ns.item, page=n) for n in range(2, len(found.get("pages", [])) + 1)]
            found["sections"] = [s for t in (found, *rest) for s in t.get("sections", [])]
        return emit(ns, found, text=_text(found))
    if ns.verb == "card":
        card = ops.knowledge.card(ns.item)
        return emit(ns, card, text=_card(card))
    if ns.verb == "create":
        return emit(ns, ops.knowledge.add_base(ns.name, owner=ns.owner))
    if ns.verb == "add-source":
        return emit(ns, _add_source(ops, ns))
    if ns.verb == "scopes":
        asked = {"plugin": ns.plugin, "source": ns.source, "query": ns.query, "parent": ns.parent}
        found = kb.sources_scopes({k: v for k, v in asked.items() if v})
        return table(ns, _rows_of(found, "scopes"), "id", "title", "kind", "parent")
    if ns.verb == "delete":
        kb.knowledge_bases_remove(ns.kb)
        return emit(ns, {"id": ns.kb, "deleted": True})
    if ns.verb == "delete-document":
        kb.items_delete(ns.item)
        return emit(ns, {"id": ns.item, "deleted": True})
    if ns.verb == "doc":
        if ns.act == "verify":
            until = {"until": ns.until} if ns.until else {}
            return emit(ns, kb.items_verify(ns.item, {"verified": True, **until}))
        if ns.act == "retire":
            return emit(ns, kb.items_retire(ns.item, {}))
        if ns.act == "restore":
            return emit(ns, kb.items_restore(ns.item))
        return emit(ns, kb.items_flag(ns.item, {"kind": ns.kind, "note": ns.note}))
    if ns.verb == "bulk":
        given = {"owner": ns.owner, "reviewDue": ns.review_due, "until": ns.until}
        body = {"ids": ns.items, "action": ns.action, **{k: v for k, v in given.items() if v}}
        return emit(ns, kb.items_bulk(body))
    if ns.verb == "set":
        return emit(ns, kb.knowledge_bases_update(ns.kb, {"retrieval": _retrieval(ns)}))
    if ns.verb == "push":
        text = Path(ns.text[1:]).read_text() if ns.text.startswith("@") else ns.text
        return emit(ns, ops.knowledge.push(ns.source, ns.name, title=ns.title, text=text))
    if ns.verb == "add-file":
        if not ns.paths and not ns.file_id:
            return refuse(ValueError("name files on disk, or --file-id for a file already in Files"))
        added = add_files(ops, ns.kb, [Path(p) for p in ns.paths], ns, ns.file_id)
        if ns.wait:
            added["run"] = _ended(kb, added["run"])
        return emit(ns, added)
    if ns.verb == "add-text":
        text = Path(ns.text[1:]).read_text() if ns.text.startswith("@") else ns.text
        return emit(ns, ops.knowledge.add_page(ns.kb, marked(ns, ns.title), text))
    if ns.verb == "sync":
        if ns.target.startswith("src_"):
            run = kb.sources_sync(ns.target, {"full": ns.full})
            return emit(ns, _ended(kb, run) if ns.wait else run)
        runs = kb.knowledge_bases_refresh(ns.target)
        return emit(ns, [_ended(kb, r) for r in runs] if ns.wait else runs)
    if ns.verb == "unanswered":
        if ns.act == "list":
            rows = every_page(
                lambda **q: kb.knowledge_bases_list_unanswered(ns.kb, status=ns.status, **q), search=ns.search
            )
            return table(ns, rows, "id", "question", "status", "count", "assignee")
        if ns.act == "assign":
            return emit(ns, kb.knowledge_bases_change(ns.question, {"assignee": ns.assignee}))
        fixed = {"fixedItemId": ns.item} if ns.item else {}
        return emit(ns, kb.knowledge_bases_change(ns.question, {"status": "solved", **fixed}))
    if ns.verb == "search":
        if ns.also:
            found = kb.knowledge_bases_search({"kbIds": [ns.kb, *ns.also], "question": ns.question})
            return emit(ns, found, text=_answer(found))
        answer = kb.knowledge_bases_query(ns.kb, {"question": ns.question})
        return emit(ns, answer, text=_answer(answer))
    if ns.verb == "changes":
        rows = every_page(kb.changes_list, kb_id=ns.kb, view=ns.view)
        return table(ns, rows, "id", "kind", "status", "title")
    if ns.verb == "change":
        return emit(ns, kb.changes_get(ns.change))
    return 2


def _ended(kb: Any, run: Any) -> Any:
    """The run once it is neither queued nor running. A failed try is queued again, so this covers the retries."""
    while run["status"] in ("queued", "running"):
        time.sleep(1)
        run = kb.sources_get_run(run["id"])
    return run


def _text(found: Any) -> str:
    """Each section's headings, then its paragraphs with their page and who read them."""
    out: list[str] = []
    for section in found.get("sections", []):
        out.append("# " + " > ".join(section.get("headingPath") or ["(no heading)"]))
        for block in section.get("blocks", []):
            at = f"p{block['page']} " if block.get("page") else ""
            out.append(f"  [{at}{block.get('readBy', 'text')}] {block.get('text', '')}")
    return "\n".join([*out, *found.get("notes", [])]) or found.get("status", "")


def _card(card: Any) -> str:
    """The card's facts on one line, its summary, then each claim with the page that states it."""
    if card.get("status") != "done":
        return str(card.get("reason") or "no card")
    facts = ", ".join(str(card[k]) for k in ("type", "author", "date") if card.get(k))
    claims = [f"  - {c['text']}" + (f" (page {c['page']})" if c.get("page") else "") for c in card.get("claims", [])]
    return "\n".join([facts, str(card.get("summary", "")), *claims])


def _rows_of(found: Any, key: str) -> list[Any]:
    return list(found.get(key) or []) if isinstance(found, dict) else []


def _add_source(ops: OpsAI, ns: argparse.Namespace) -> Any:
    fields: dict[str, Any] = {}
    if ns.plugin:
        values = {}
        for pair in ns.value:
            name, _, ids = pair.partition("=")
            values[name] = [i for i in ids.split(",") if i]
        fields["config"] = {"plugin": ns.plugin, "source": ns.source, "values": values}
    if ns.access is not None:
        fields["access"] = ns.access
    return ops.knowledge.add_source(ns.name, ns.kb, type=ns.type or ("tool" if ns.plugin else "push"), **fields)


def _retrieval(ns: argparse.Namespace) -> dict[str, Any]:
    """Only what was named, so the base's other retrieval settings stay as they are."""
    out: dict[str, Any] = {}
    if ns.rerank:
        out["rerank"] = ns.rerank == "on"
    if ns.query_model:
        out["queryModel"] = ns.query_model
    if ns.rewrite:
        out["rewrite"] = ns.rewrite
    if ns.rewrite_instructions is not None:
        out["rewriteInstructions"] = ns.rewrite_instructions
    return out


def add_files(
    ops: OpsAI, kb: str, paths: list[Path], ns: argparse.Namespace | None = None, file_ids: list[str] | None = None
) -> Any:
    """The knowledge base's Add files: each file uploaded to Files for knowledge, or named by its id when it is already
    there, then added to the base's documents source, which syncs them. A folder stands for every file in it, each
    kept under its path from the folder; hidden files are left out."""
    ids = list(file_ids or [])
    names: dict[str, str] = {}
    for path, kept in _named(paths):
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        name = marked(ns, path.name) if ns is not None else path.name
        made = ops.upload(name, path.read_bytes(), mime=mime, purpose=PURPOSE)
        ids.append(str(made.get("id") or made.get("fileId")))
        if kept != path.name:
            names[ids[-1]] = marked(ns, kept) if ns is not None else kept
    # The route takes 50 files at a time.
    answers: list[Any] = []
    for start in range(0, max(len(ids), 1), 50):
        batch = ids[start : start + 50]
        held = {i: names[i] for i in batch if i in names}
        body: dict[str, Any] = {"fileIds": batch, **({"names": held} if held else {})}
        answers.append(ops.raw.kb.knowledge_bases_add_documents(kb, body))
    if len(answers) == 1:
        return answers[0]
    return {**answers[-1], "files": [f for a in answers for f in a["files"]]}


def _named(paths: list[Path]) -> list[tuple[Path, str]]:
    """Each file on disk with the name to keep its document under: the path from an added folder, the folder's name
    first as the console sends it; a file named by itself keeps its base name, with as many parent folders as it takes
    to tell it from another of that name."""
    found: list[tuple[Path, str]] = []
    alone: list[Path] = []
    for path in paths:
        if not path.is_dir():
            alone.append(path)
            continue
        root = path.resolve()
        for file in sorted(root.rglob("*")):
            inside = file.relative_to(root)
            if file.is_file() and not any(part.startswith(".") for part in inside.parts):
                found.append((file, (Path(root.name) / inside).as_posix()))
    full = [p.resolve() for p in alone]
    for path, at in zip(alone, full, strict=True):
        depth = 1
        while depth < len(at.parts) - 1 and any(o != at and o.parts[-depth:] == at.parts[-depth:] for o in full):
            depth += 1
        found.append((path, "/".join(at.parts[-depth:])))
    return found


def _answer(answer: Any) -> str:
    if not isinstance(answer, dict):
        return short(answer, 400)
    written = str(answer.get("answer") or answer.get("text") or "").strip()
    # A search across bases writes no answer, so only its passages print.
    lines = [written or "(no answer)"] if "answers" not in answer else []
    # `passages` carry each piece's number and place, as --json prints them and the pieces tab shows them; `chunks` and
    # `citations` carry only one of the two, so they are read when a reply has no passages.
    for hit in answer.get("passages") or answer.get("chunks") or answer.get("results") or answer.get("citations") or []:
        if isinstance(hit, dict):
            title = hit.get("title") or hit.get("documentTitle") or hit.get("itemId")
            number = f"#{hit['pieceNumber']}" if hit.get("pieceNumber") else ""
            where = " ".join(part for part in (number, hit.get("location") or "") if part)
            head = " ".join(str(part) for part in (hit.get("score", ""), title, where) if part not in ("", None))
            lines.append(f"  {head}: {short(hit.get('text') or hit.get('snippet') or '', 120)}")
    return "\n".join(lines)
