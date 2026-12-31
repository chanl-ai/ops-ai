"""`opsai kb`: knowledge bases as the Knowledge pages show them. Bases and their documents, sources and their items,
adding a file or a written page, syncing, the playground's question, and the changes waiting on review."""

from __future__ import annotations

import argparse
import json
import mimetypes
import re
import sys
import time
from pathlib import Path
from typing import Any

from ops_ai import OpsAI
from ops_ai._transport import every_page
from ops_ai.errors import EXIT_CODES, BadRequest, Conflict, NotFound
from ops_ai.folder import OUTSIDE_FOLDER, Skipped, files_in

from .common import client, emit, marked, parser, refuse, short, table, values, verb_options

PURPOSE = "knowledge_source"
# What the add route takes: files in one call, and characters in the name a document is kept under.
FILES_AT_ONCE = 50
NAME_LIMIT = 400
# The views of the changes list, as the Changes page's tabs name them; the first is what waits on review.
CHANGE_VIEWS = ("open", "mine", "resolved", "all")
# How a search's filters combine, and the operator of a filter given as KEY=VALUE.
FILTER_MATCHES = ("all", "any")
FILTER_IS = "is"
# A source's reading and cleaning settings, as the service keeps them: each cleaning switch with its key.
OCR_MODES = ("off", "auto", "always")
DUPLICATES = ("flag", "skip")
CLEANING_SWITCHES = {
    "furniture": ("furniture", "drop what the reading marked as page headers, footers and page numbers"),
    "main-content": ("mainContent", "keep only what the reading marked as a page's main content"),
    "site-repeats": ("siteRepeats", "drop lines repeated across a website's pages"),
}
# What a `--settings` file may hold: the settings a source keeps, and nothing that says which source it is.
SOURCE_SETTINGS = (
    "collection",
    "owner",
    "sensitivity",
    "tags",
    "schedule",
    "parsing",
    "cleaning",
    "ingest",
    "rules",
    "metadataMapping",
    "aiCeiling",
    "trust",
)
SET_SOURCE = (
    "Change a source's settings; only what is named changes. Changing --ocr reads every file of the source again. "
    "Changing a cleaning switch, --duplicates, --split or a settings file's metadataMapping splits the stored readings "
    "again and reads no file. Both run in the background. --split replaces the whole list of steps, so name every step "
    "to keep. Rules are applied at the next sync, and a settings file's trust at the next question."
)
PREVIEW_SPLIT = (
    "Split one of the source's documents with other settings and print what would change, before saving them with "
    "`opsai kb set-source`. Nothing is saved and no file is read again. A step that asks a model is left out "
    "and named; --ai-cleaning asks it to run ai_clean, where the steps have it on, and prints what it leaves out."
)
# Why cleaning removes a part of a document, in words, by its rule.
RULE_WORDS = {
    "furniture": "page furniture",
    "outside_main": "outside the main content",
    "repeated_line": "repeated across the site",
    "boilerplate": "boilerplate line",
    "left_out": "left out by a person",
    "sample_data": "sample data in a picture of a screen",
}
# Why a path of an added folder was not sent, in words, by its code.
SKIPPED_WORDS = {OUTSIDE_FOLDER: "it is a link that leads out of the folder"}
# What a plugin source's input takes, in words, by the type its plugin declares.
INPUT_WORDS = {"boolean": "true or false", "integer": "a whole number", "number": "a number"}
# What a base's search and its rewrite step can be set to, as the service keeps them.
SEARCH_MODES = ("keyword", "meaning", "hybrid")
REWRITE_MODES = ("off", "rewrite")


def main(argv: list[str]) -> int:
    ns = build_parser().parse_args(argv)
    try:
        return _dispatch(ns, client(ns))
    except Exception as exc:
        return refuse(exc)


def build_parser() -> argparse.ArgumentParser:
    """Every `opsai kb` verb with its options; parsing with it sends nothing."""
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
    settings = [*common, _source_options()]
    add_source = sub.add_parser("add-source", parents=settings, help="a source feeding knowledge bases")
    add_source.add_argument("name")
    add_source.add_argument("--kb", action="append", required=True, help="a knowledge base id; repeat for several")
    add_source.add_argument("--type", help="the source type; push (the default) takes items from `opsai kb push`")
    add_source.add_argument("--plugin", help="a plugin's source, e.g. opsai.sharepoint; the type is then tool")
    add_source.add_argument("--source", help="which of the plugin's sources, e.g. files")
    add_source.add_argument(
        "--value",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="one input of the plugin's source, in the type it declares: ids as a,b; true or false; a number; repeat",
    )
    add_source.add_argument("--access", help="who reads its documents; team (the default) is the only value")
    set_source = sub.add_parser(
        "set-source",
        parents=settings,
        help="a source's settings, as its Settings tab sets them; only what is named changes",
        description=SET_SOURCE,
    )
    set_source.add_argument("source")
    preview = sub.add_parser(
        "preview-split",
        parents=[*common, _split_options()],
        help="what other cleaning and split settings would make of one document, before saving them",
        description=PREVIEW_SPLIT,
    )
    preview.add_argument("source")
    preview.add_argument("--item", required=True, help="the document's id, as `opsai kb documents` lists it")
    preview.add_argument(
        "--ai-cleaning", action="store_true", help="ask the source's model to run AI cleaning (ai_clean) on it"
    )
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
    set_ = sub.add_parser("set", parents=common, help="a base's search settings, as its Settings tab sets them")
    set_.add_argument("kb")
    set_.add_argument("--mode", choices=SEARCH_MODES, help="search by keywords, by meaning, or both (hybrid)")
    set_.add_argument(
        "--meaning-weight", type=float, help="the mix of the two in a hybrid search: 0 is all keywords, 1 all meaning"
    )
    set_.add_argument(
        "--keyword-floor", type=float, help="the least share of the question's words a passage holds, 0 to 1"
    )
    set_.add_argument("--meaning-floor", type=float, help="the least a passage is like the question in meaning, 0 to 1")
    set_.add_argument("--passages", type=int, help="how many passages a search returns, 1 to 50")
    set_.add_argument(
        "--chunks-per-document", type=int, help="the most chunks of one document a search returns, 1 to 5"
    )
    set_.add_argument(
        "--answer-keyword-floor",
        type=float,
        help="the share of the question's words at which a chunk answers it, 0 to 1; with every chunk under both "
        "answer floors a search says nothing answers",
    )
    set_.add_argument(
        "--answer-meaning-floor", type=float, help="how alike in meaning a chunk must be to answer the question, 0 to 1"
    )
    set_.add_argument("--rerank", choices=["on", "off"])
    set_.add_argument("--rank-floor", type=float, help="the lowest score of a rerank a chunk is returned with, 0 to 10")
    set_.add_argument("--query-model", help="the model alias rerank and rewrite call")
    set_.add_argument("--rewrite", choices=REWRITE_MODES, help="rewrite the question before it is searched, or off")
    set_.add_argument("--rewrite-instructions", help="what the rewrite is told, up to 1,000 characters")
    push = sub.add_parser("push", parents=common, help="put one item into a push source; the same item is unchanged")
    push.add_argument("source")
    push.add_argument("--name", required=True, help="the item's name in the source, e.g. fees/overdraft")
    push.add_argument("--title", required=True)
    push.add_argument("--text", required=True, help="the item's text, or @file to read it from a file")
    push.add_argument("--url", help="the page the item came from, which an answer that cites it links to")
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
    sync.add_argument(
        "--full", action="store_true", help="with a source id: read every item again, not only what changed"
    )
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
    search.add_argument("--collection", help="only passages of this collection")
    search.add_argument(
        "--filter",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="only passages whose document detail KEY is VALUE; repeat for several",
    )
    search.add_argument("--match", choices=FILTER_MATCHES, help="pass all the filters (the default) or any one of them")
    search.add_argument("--limit", type=int, help="at most this many passages, 1 to 20, and never more than the base's")
    search.add_argument(
        "--keyword-floor", type=float, help="the least share of the question's words a passage holds, 0 to 1"
    )
    search.add_argument(
        "--meaning-floor", type=float, help="the least a passage is like the question in meaning, 0 to 1"
    )
    changes = sub.add_parser("changes", parents=common, help="knowledge changes waiting on review")
    changes.add_argument("--kb", help="only changes to this knowledge base's documents")
    changes.add_argument(
        "--view", choices=CHANGE_VIEWS, default=CHANGE_VIEWS[0], help="open (the default), mine, resolved or all"
    )
    sub.add_parser("change", parents=common, help="one knowledge change").add_argument("change")
    return ap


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
            return _synced(ns, _ended(kb, run) if ns.wait else run)
        if ns.of or ns.wait or ns.source == "retry-failed":
            return refuse(ValueError("give a source id, or retry-failed and a source id"))
        return emit(ns, kb.sources_get(ns.source))
    if ns.verb == "items":
        rows = every_page(lambda **q: kb.sources_list_items(ns.source, **q), search=ns.search)
        return table(ns, rows, "id", "title", "status", "mimeType")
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
    if ns.verb == "set-source":
        changed = _source_settings(ns)
        if not changed:
            raise ValueError(
                "name at least one setting to change, such as --ocr off; `opsai kb set-source -h` lists them"
            )
        return emit(ns, kb.sources_update(ns.source, changed))
    if ns.verb == "preview-split":
        tried = _source_settings(ns)
        if other := sorted(set(tried) - {"cleaning", "ingest"}):
            raise ValueError(f"a preview tries only cleaning and ingest settings, not {', '.join(other)}")
        found = kb.sources_preview_split(ns.source, {"itemId": ns.item, "aiCleaning": ns.ai_cleaning, **tried})
        return emit(ns, found, text=_preview(found))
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
        link = {"url": ns.url} if ns.url else {}
        return emit(ns, ops.knowledge.push(ns.source, ns.name, title=ns.title, text=text, **link))
    if ns.verb == "add-file":
        if not ns.paths and not ns.file_id:
            return refuse(ValueError("name files on disk, or --file-id for a file already in Files"))
        added, refused = add_files(ops, ns.kb, [Path(p) for p in ns.paths], ns, ns.file_id)
        if ns.wait:
            added["run"] = _ended(kb, added["run"])
            if "runs" in added:
                added["runs"] = [_ended(kb, run) for run in added["runs"]]
        return _synced(ns, added, added.get("runs") or [added.get("run")]) or (EXIT_CODES["refused"] if refused else 0)
    if ns.verb == "add-text":
        text = Path(ns.text[1:]).read_text() if ns.text.startswith("@") else ns.text
        return emit(ns, ops.knowledge.add_page(ns.kb, marked(ns, ns.title), text))
    if ns.verb == "sync":
        if ns.target.startswith("src_"):
            run = kb.sources_sync(ns.target, {"full": ns.full})
            return _synced(ns, _ended(kb, run) if ns.wait else run)
        if ns.full:
            raise ValueError("--full takes a source id (src_...); `opsai kb sources` lists them")
        done = ops.knowledge.refresh(ns.target)
        runs = done["runs"]
        for s in done["skipped"]:
            # Beside the runs, never among them: what a script reads on stdout stays the list of runs.
            sys.stderr.write(f"skipped {s['name'] or s['sourceId']}: {s['reason']}\n")
        return _synced(ns, [_ended(kb, r) for r in runs] if ns.wait else runs)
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
            found = kb.knowledge_bases_search({"kbIds": [ns.kb, *ns.also], "question": ns.question, **_narrowed(ns)})
            return emit(ns, found, text=_answer(found))
        answer = kb.knowledge_bases_query(ns.kb, {"question": ns.question, **_narrowed(ns)})
        return emit(ns, answer, text=_answer(answer))
    if ns.verb == "changes":
        rows = every_page(kb.changes_list, kb_id=ns.kb, view=ns.view)
        return table(ns, rows, "id", "origin", "status", "documentTitle", "summary")
    if ns.verb == "change":
        return emit(ns, kb.changes_get(ns.change))
    return 2


def _ended(kb: Any, run: Any) -> Any:
    """The run once it is neither queued nor running. A failed try is queued again, so this covers the retries."""
    while run["status"] in ("queued", "running"):
        time.sleep(1)
        run = kb.sources_get_run(run["id"])
    return run


def _synced(ns: argparse.Namespace, data: Any, runs: list[Any] | None = None) -> int:
    """Prints a sync's reply, then one line on stderr for each run that failed, with its counts and errors. The exit
    status is then that of a failed app, so a script need not read the runs. `runs` names them if `data` holds more."""
    emit(ns, data)
    held = runs if runs is not None else data if isinstance(data, list) else [data]
    failed = [r for r in held if isinstance(r, dict) and r.get("status") == "failed"]
    for run in failed:
        counts = ", ".join(f"{name} {n}" for name, n in (run.get("counts") or {}).items() if n)
        why = "; ".join(str(e.get("message") or e.get("errorClass")) for e in run.get("errors") or [])
        said = ". ".join(part.rstrip(".") for part in (counts, why) if part)
        sys.stderr.write(f"{run.get('sourceId')}: sync failed{': ' + said if said else ''}.\n")
    return EXIT_CODES["upstream"] if failed else 0


def _text(found: Any) -> str:
    """Each section's headings, then its paragraphs with their page and who read them."""
    out: list[str] = []
    for section in found.get("sections", []):
        out.append("# " + " > ".join(section.get("headingPath") or ["(no heading)"]))
        for block in section.get("blocks", []):
            at = f"p{block['page']} " if block.get("page") else ""
            out.append(f"  [{at}{block.get('readBy', 'text')}] {block.get('text', '')}")
    return "\n".join([*out, *found.get("notes", [])]) or found.get("status", "")


def _preview(found: Any) -> str:
    """Both counts, the first chunks under the settings tried, then what cleaning would remove, each with why."""
    now, then, removed = found["now"], found["then"], found["removed"]
    sizes = f"now {now['count']} chunks of {now['averageTokens']} tokens on average, "
    sizes += f"with these settings {then['count']} of {then['averageTokens']}"
    out = [sizes + (" (the same)" if found["same"] else "")]
    for chunk in then["chunks"]:
        at = f"p{chunk['page']} " if chunk.get("page") else ""
        mark = f", {chunk['change']}" if chunk.get("change") else ""
        out.append(f"  #{chunk['position'] + 1} [{at}{chunk['tokens']} tokens{mark}] {short(chunk['text'], 120)}")
    if left := then["count"] - len(then["chunks"]):
        out.append(f"  and {left} more")
    if removed["count"]:
        only = f", {removed['added']} only with these settings" if removed["added"] else ""
        out.append(f"removed by cleaning: {removed['count']}{only}")
        out += [f"  [{RULE_WORDS.get(b['rule'], b['rule'])}] {short(b['text'], 120)}" for b in removed["blocks"]]
        if left := removed["count"] - len(removed["blocks"]):
            out.append(f"  and {left} more")
    out.extend(found["notes"])
    if found["notApplied"]:
        out.append(f"not tried, since they ask a model: {', '.join(found['notApplied'])}")
    return "\n".join(out)


def _card(card: Any) -> str:
    """The card's facts on one line, its summary, then each claim with the page that states it."""
    if card.get("status") != "done":
        return str(card.get("reason") or "no card")
    facts = ", ".join(str(card[k]) for k in ("type", "author", "date") if card.get(k))
    claims = [f"  - {c['text']}" + (f" (page {c['page']})" if c.get("page") else "") for c in card.get("claims", [])]
    return "\n".join([facts, str(card.get("summary", "")), *claims])


def _rows_of(found: Any, key: str) -> list[Any]:
    return list(found.get(key) or []) if isinstance(found, dict) else []


def _values(ops: OpsAI, ns: argparse.Namespace) -> dict[str, Any]:
    """Each `--value` in the type the plugin's source declares for that input, as Add source sends it: the kinds list
    names every input of every source a team can add. An input the source does not declare, or a source the list does
    not hold, goes as a list of text, for the service to judge."""
    kinds = ops.raw.kb.sources_kinds() if ns.value else []
    kind = next(
        (k for k in kinds if isinstance(k, dict) and (k.get("plugin"), k.get("source")) == (ns.plugin, ns.source)), {}
    )
    declared = kind.get("inputs") if isinstance(kind.get("inputs"), dict) else {}
    out: dict[str, Any] = {}
    for pair in ns.value:
        name, _, text = pair.partition("=")
        spec = declared.get(name)
        out[name] = _typed(name, text, spec.get("type") if isinstance(spec, dict) else None)
    return out


def _typed(name: str, text: str, declared: object) -> Any:
    """One value as its input's declared type; text that is not of that type is refused with the input named."""
    try:
        if declared == "boolean":
            return {"true": True, "false": False}[text.strip().lower()]
        if declared == "integer":
            return int(text)
        if declared == "number":
            return float(text)
    except (KeyError, ValueError):
        raise ValueError(
            f"{name}: {text!r} is not {INPUT_WORDS[str(declared)]}, which this source takes for it"
        ) from None
    if declared == "string":
        return text
    return [item for item in text.split(",") if item]


def _source_options() -> argparse.ArgumentParser:
    """The settings a source keeps, for `add-source` and `set-source` alike."""
    parent = argparse.ArgumentParser(add_help=False, parents=[_split_options()])
    held = parent.add_argument_group("source settings")
    held.add_argument("--collection", help="the collection its documents belong to, which a search can be kept to")
    held.add_argument("--owner", help="the person who answers for the source")
    held.add_argument("--sensitivity", help="how sensitive its documents are, e.g. internal or confidential")
    held.add_argument("--tags", metavar="TAG[,TAG]", help='its tags, replacing the ones it has; "" removes them all')
    held.add_argument(
        "--ocr", choices=OCR_MODES, help="read text from page pictures: never, when a page needs it, always"
    )
    held.add_argument(
        "--duplicates", choices=DUPLICATES, help="a document whose text another already holds: flag or skip"
    )
    return parent


def _split_options() -> argparse.ArgumentParser:
    """The settings that decide what of a document is kept and how it is split, for every command that takes them."""
    parent = argparse.ArgumentParser(add_help=False)
    held = parent.add_argument_group("cleaning and split")
    for option, (_, what) in CLEANING_SWITCHES.items():
        held.add_argument(f"--{option}", choices=["on", "off"], help=what)
    held.add_argument(
        "--split", metavar="STEP[,STEP]", help="the steps its documents are split by, e.g. structure,context_headers"
    )
    held.add_argument(
        "--settings",
        metavar="@FILE.json",
        help="settings with many parts (ingest sizes, rules, schedule) as the API takes them; named options win",
    )
    return parent


def _source_settings(ns: argparse.Namespace) -> dict[str, Any]:
    """Only the settings named, in the shape a source's create and update take: the file's first, then each option
    over it, a stage's keys merged so an option changes one key of the stage and not the others."""
    out: dict[str, Any] = {}
    if ns.settings:
        if not ns.settings.startswith("@"):
            raise ValueError("--settings takes a JSON file as @file.json")
        out = json.loads(Path(ns.settings[1:]).read_text())
        if not isinstance(out, dict):
            raise ValueError(f'{ns.settings[1:]}: the settings are a JSON object, such as {{"rules": []}}')
        other = sorted(set(out) - set(SOURCE_SETTINGS))
        if other:
            raise ValueError(
                f"{ns.settings[1:]}: {', '.join(other)} cannot be set from a settings file, "
                f"which holds only {', '.join(SOURCE_SETTINGS)}"
            )
    # A preview takes only the cleaning and split options, so the others may not be there.
    for name in ("collection", "owner", "sensitivity"):
        if getattr(ns, name, None) is not None:
            out[name] = getattr(ns, name)
    if getattr(ns, "tags", None) is not None:
        out["tags"] = [tag.strip() for tag in ns.tags.split(",") if tag.strip()]
    cleaning: dict[str, Any] = {
        key: getattr(ns, option.replace("-", "_")) == "on"
        for option, (key, _) in CLEANING_SWITCHES.items()
        if getattr(ns, option.replace("-", "_"))
    }
    if getattr(ns, "duplicates", None):
        cleaning["duplicates"] = ns.duplicates
    stages: dict[str, dict[str, Any]] = {
        "parsing": {"ocr": ns.ocr} if getattr(ns, "ocr", None) else {},
        "cleaning": cleaning,
        "ingest": {"strategies": [step.strip() for step in ns.split.split(",") if step.strip()]} if ns.split else {},
    }
    for stage, named in stages.items():
        if named:
            out[stage] = {**(out.get(stage) or {}), **named}
    return out


def _add_source(ops: OpsAI, ns: argparse.Namespace) -> Any:
    fields: dict[str, Any] = {}
    if ns.plugin:
        fields["config"] = {"plugin": ns.plugin, "source": ns.source, "values": _values(ops, ns)}
    if ns.access is not None:
        fields["access"] = ns.access
    fields.update(_source_settings(ns))
    return ops.knowledge.add_source(ns.name, ns.kb, type=ns.type or ("tool" if ns.plugin else "push"), **fields)


def _narrowed(ns: argparse.Namespace) -> dict[str, Any]:
    """What one search asks on top of the base's own settings, as the Playground sends it: only what was named. A
    floor under the base's own changes nothing, since a question narrows a search and never widens it."""
    out: dict[str, Any] = {}
    if ns.collection:
        out["collection"] = ns.collection
    conditions = [
        {"key": key, "op": FILTER_IS, "value": value} for pair in ns.filter for key, value in values([pair]).items()
    ]
    if ns.match and not conditions:
        raise ValueError("--match chooses between filters: give at least one --filter KEY=VALUE")
    if conditions:
        out["filters"] = {"match": ns.match or FILTER_MATCHES[0], "conditions": conditions}
    if ns.keyword_floor is not None:
        out["threshold"] = ns.keyword_floor
    if ns.meaning_floor is not None:
        out["meaningThreshold"] = ns.meaning_floor
    if ns.limit is not None:
        out["limit"] = ns.limit
    return out


# Each `opsai kb set` option with the retrieval setting it saves.
RETRIEVAL_OPTIONS = {
    "mode": "searchMode",
    "meaning_weight": "hybridWeight",
    "keyword_floor": "threshold",
    "meaning_floor": "meaningThreshold",
    "passages": "chunkLimit",
    "chunks_per_document": "chunksPerDocument",
    "answer_keyword_floor": "answerThreshold",
    "answer_meaning_floor": "answerMeaningThreshold",
    "rank_floor": "rerankThreshold",
    "query_model": "queryModel",
    "rewrite": "rewrite",
    "rewrite_instructions": "rewriteInstructions",
}


def _retrieval(ns: argparse.Namespace) -> dict[str, Any]:
    """Only what was named, so the base's other retrieval settings stay as they are. A value out of range is the
    service's to refuse. Nothing named is refused here: an empty save changes nothing and reads as if it had."""
    out: dict[str, Any] = {
        key: getattr(ns, name) for name, key in RETRIEVAL_OPTIONS.items() if getattr(ns, name) is not None
    }
    if ns.rerank:
        out["rerank"] = ns.rerank == "on"
    if not out:
        raise ValueError("name at least one setting to change, such as --rerank off; `opsai kb set -h` lists them")
    return out


def add_files(
    ops: OpsAI, kb: str, paths: list[Path], ns: argparse.Namespace | None = None, file_ids: list[str] | None = None
) -> tuple[Any, int]:
    """The knowledge base's Add files: each file uploaded to Files for knowledge, or named by its id when it is already
    there, then added to the base's documents source, which syncs them. A folder stands for every file in it, each
    kept under its path from the folder; hidden and system files are left out.

    Answers the service's reply and how many files were refused. A refused file is named on stderr and the rest are
    added; when none is left, the first refusal is raised."""
    refused: list[Exception] = []

    def refuse_file(name: str, why: Exception) -> None:
        refused.append(why)
        sys.stderr.write(f"{name} was not added: {why}\n")

    found, skipped = _named(paths)
    for left_out in skipped:
        # On the error stream, so what is printed for --json stays the service's reply.
        sys.stderr.write(f"{left_out.inside} was not sent: {SKIPPED_WORDS[left_out.code]} ({left_out.code})\n")
    ids = list(file_ids or [])
    names: dict[str, str] = {}
    said: dict[str, str] = {}
    for nth, (path, kept) in enumerate(found, 1):
        name, keep = (marked(ns, path.name), marked(ns, kept)) if ns is not None else (path.name, kept)
        if len(keep) > NAME_LIMIT:
            refuse_file(kept, ValueError(f"its path is {len(keep)} characters; a document's name holds {NAME_LIMIT}"))
        else:
            mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            try:
                made = ops.upload(name, path.read_bytes(), mime=mime, purpose=PURPOSE)
            except (BadRequest, Conflict) as e:
                refuse_file(kept, e)
            else:
                ids.append(str(made.get("id") or made.get("fileId")))
                said[ids[-1]] = kept
                if kept != path.name:
                    names[ids[-1]] = keep
        if len(found) > 1 and (nth % 25 == 0 or nth == len(found)):
            sys.stderr.write(f"{nth} of {len(found)} files read\n")
    answers: list[Any] = []
    for start in range(0, len(ids), FILES_AT_ONCE):
        batch = ids[start : start + FILES_AT_ONCE]
        while batch:
            held = {i: names[i] for i in batch if i in names}
            body: dict[str, Any] = {"fileIds": batch, **({"names": held} if held else {})}
            try:
                answers.append(ops.raw.kb.knowledge_bases_add_documents(kb, body))
                break
            except (BadRequest, Conflict, NotFound) as e:
                # The route refuses the whole call for one file and names it. A refusal that names none is about the
                # base or the person, so it stops the add.
                about = next((i for i in batch if re.search(rf"\b{re.escape(i)}\b", str(e))), None)
                if about is None:
                    raise
                refuse_file(said.get(about, about), e)
                batch = [i for i in batch if i != about]
    if not answers:
        raise refused[0] if refused else ValueError("there is no file to add in what was named")
    if len(answers) == 1:
        return answers[0], len(refused)
    # A sync still waiting takes the files of the next call too, so two answers may carry one run.
    runs = {a["run"]["id"]: a["run"] for a in answers if a.get("run")}
    return {**answers[-1], "files": [f for a in answers for f in a["files"]], "runs": list(runs.values())}, len(refused)


def _named(paths: list[Path]) -> tuple[list[tuple[Path, str]], list[Skipped]]:
    """Each file on disk with the name to keep its document under, and what was left out of an added folder: a file
    of a folder keeps its path from the folder, the folder's name first as the console sends it; a file named by
    itself keeps its base name. Two folders, or two files, of one name each take as many parent folders as it takes
    to tell them apart."""
    found: list[tuple[Path, str]] = []
    skipped: list[Skipped] = []
    folders = [p.resolve() for p in paths if p.is_dir()]
    for root in folders:
        first = _told_apart(root, folders)
        inside, left_out = files_in(root)
        found += [(file.path, f"{first}/{file.inside}") for file in inside]
        skipped += [Skipped(f"{first}/{s.inside}", s.code) for s in left_out]
    alone = [p for p in paths if not p.is_dir()]
    full = [p.resolve() for p in alone]
    found += [(path, _told_apart(at, full)) for path, at in zip(alone, full, strict=True)]
    return found, skipped


def _told_apart(at: Path, others: list[Path]) -> str:
    """The end of a path that tells it from the others given with it: its last name, with as many parent folders as it
    takes when another ends in the same name (`p/docs` and `q/docs`)."""
    depth = 1
    while depth < len(at.parts) - 1 and any(o != at and o.parts[-depth:] == at.parts[-depth:] for o in others):
        depth += 1
    return "/".join(at.parts[-depth:])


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
    return "\n".join([*lines, *_skipped_steps(answer), *_cost(answer.get("cost") or {})])


def _skipped_steps(answer: dict[str, Any]) -> list[str]:
    """One line for each step of the search that did not run, with the service's reason in plain words."""
    lanes = [(f"{s['lane']} search", s["reason"]) for s in (answer.get("lanes") or {}).get("skipped") or []]
    around = [(step, (answer.get(step) or {}).get("skipped")) for step in ("rewrite", "rerank")]
    steps = [*lanes, *around, ("answer", answer.get("answerSkipped"))]
    return [f"skipped {step}: {str(why).replace('_', ' ')}" for step, why in steps if why]


def _cost(cost: dict[str, Any]) -> list[str]:
    """The tokens of each step that asked a model, in one line, and which calls came back with no count."""
    spent = {"embedding": cost.get("embeddingTokens") or 0}
    silent: list[str] = []
    for step in ("rewrite", "rerank", "answer"):
        if used := cost.get(step):
            spent[step] = used["inputTokens"] + used["outputTokens"]
            if none := used.get("unreported"):
                silent.append(f"{none} of {used['calls']} {step} calls gave no count")
    said = ", ".join(f"{n:,} {step}" for step, n in spent.items() if n or step != "embedding")
    return [f"cost: {said} tokens" + (f" ({'; '.join(silent)})" if silent else "")] if said else []
