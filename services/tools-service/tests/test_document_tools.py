"""The document tools (create_document, view_document, edit_document) and what read_file says of a written item, by
failure mode, security first: an edit that reaches Files as more than the operation asked for, as the service's, or
in a turn, run or author the model named (D1); the same edit sent twice in one reply applied twice (D2); a write
refused for a piece changed meanwhile that leaves the agent unable to go on (D3); an operation Files refuses told
without its reason (D4); an item made, read or written with nobody behind the call, as a schedule's is (D5); a long
item that floods the model, or is cut without a word (D6); an item written for a person who may not add files, or
one told about to a person who may not open it (D7); the tools left out of the list, or listed so that a model
cannot fill their arguments (D8).

Kept from the tools these replace: what read_file and read_document say of a written item (F1, F2); a new item whose
reply was lost made twice (K1), or told as one that was never made (K2); a second try at a person's message that
makes its items again or takes one for another (K3), that finds the item deleted and makes two or none (K4), or that
makes a second item when the first could not be read (K5); and a written item route that takes the service's word
for whom it acts (G1).

Both services run as processes (document_stack.py)."""

from __future__ import annotations

import json
import re
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest

from ops_identity.testing import service_token
from ops_service_kit.settings import Settings

from .document_stack import (
    OTHER_TEAM,
    PIECES,
    SIGNERS,
    TEAM,
    WRITTEN,
    Stack,
    document_stack,
    email,
    person_token,
    texts,
)
from .test_file_tools import LEVY_ID

WAS = PIECES[1]["text"]
CASH = "Cash is 18% of the portfolio."
# The most one answer of view_document holds, as the text of any file (file_tools.TEXT_LIMIT).
LIMIT = 20_000
# Each file tool as an agent calls it, with what it takes beside the file.
FILE_READS: list[tuple[str, dict[str, Any]]] = [("read_file", {}), ("read_document", {"documentType": LEVY_ID})]
# What the server sets, as a model might name it for itself.
CLAIMED = {
    "author": "ceo@bank.test",
    "threadId": "thr_other",
    "turnId": "turn_0",
    "runId": "run_other",
    "sittingId": "sit_other",
}


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Generator[Stack]:
    with document_stack(tmp_path_factory.mktemp("documents")) as running:
        yield running


def _create(title: str = "Annual review", **more: Any) -> dict[str, Any]:
    return {"kind": "document", "title": title, "pieces": PIECES, **more}


def _edit(doc: str, base: int, *ops: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"id": doc, "baseRevision": base, "ops": [*ops], **more}


def _reword(piece: str, text: str = CASH) -> dict[str, Any]:
    return {"op": "replace", "id": piece, "piece": {"kind": "text", "text": text}}


def _made(stack: Stack, tenant: str, **how: Any) -> tuple[str, str]:
    """A document of PIECES made in an earlier turn: its id, and the id of the text under Cash."""
    item = stack.item(tenant, **how)
    return item["id"], item["pieces"][1]["id"]


def test_a_write_reaches_files_as_asked_for_the_asking_person_in_the_servers_own_turn(
    stack: Stack, tenant: str
) -> None:
    """D1. An argument the tool does not declare may be refused or dropped; either way Files is sent the one
    operation, the person's token and the turn and run of the call's run context, and every other piece stays."""
    doc, cash = _made(stack, tenant)
    before = stack.stored(tenant, doc)["pieces"]
    op = _reword(cash)
    stack.edge.sent.clear()
    stack.call(tenant, "edit_document", _edit(doc, 1, op, **CLAIMED), thread="thr_mine")
    plain = stack.call(tenant, "edit_document", _edit(doc, 1, op), thread="thr_mine", step=2)
    assert plain.ok, plain.text
    edits = [s for s in stack.edge.sent if s.path == f"{WRITTEN}/{doc}/edits"]
    assert edits, stack.edge.asked
    for sent in edits:
        assert sent.body == {"baseRevision": 1, "ops": [op], "turnId": "turn_1", "runId": "run_1"}, sent.body
        act: dict[str, Any] = sent.person.get("act") or {}
        proved = (sent.person.get("email"), sent.person.get("team_id"), act.get("sub"))
        assert proved == (email("writer"), TEAM, "service:tools"), sent.person
    after = stack.stored(tenant, doc)
    assert (plain.said["revision"], after["revision"]) == (2, 2), plain.text
    assert [(p["id"], p["text"]) for p in plain.said["pieces"]] == [(cash, CASH)], plain.text
    assert after["pieces"] == [{**p, "text": CASH} if p["id"] == cash else p for p in before]

    unnamed = stack.call(tenant, "edit_document", _edit(doc, 2, _reword(cash, "Cash is 3%.")), turn=None, step=3)
    assert not unnamed.ok and unnamed.said.get("code") == "turn_required", unnamed.text
    assert texts(stack.stored(tenant, doc))[cash] == CASH
    # A read is refused too: the answer of a step outside a chat is kept where more people than the maker look.
    unread = stack.call(tenant, "view_document", {"id": doc}, turn=None, step=7)
    assert not unread.ok and unread.said.get("code") == "turn_required", unread.text

    stack.edge.sent.clear()
    stack.call(tenant, "create_document", _create("Claimed", **CLAIMED), thread="thr_mine", step=4)
    made = stack.call(tenant, "create_document", _create("Plain"), thread="thr_mine", step=5)
    assert made.ok, made.text
    starts = [s for s in stack.edge.sent if (s.method, s.path) == ("POST", WRITTEN)]
    assert starts, stack.edge.asked
    for sent in starts:
        named = [sent.body.get(k) for k in ("threadId", "turnId", "runId", "author", "sittingId")]
        assert named == ["thr_mine", "turn_1", "run_1", None, None], sent.body
        assert sent.person.get("email") == email("writer"), sent.person
    assert stack.stored(tenant, made.said["id"])["threadId"] == "thr_mine"
    held = stack.items(tenant)
    # Files takes an item with no turn as made by the person's own hand, so the tool refuses before it asks.
    unnamed = stack.call(tenant, "create_document", _create("Unnamed"), thread="thr_mine", turn=None, step=6)
    assert not unnamed.ok and unnamed.said.get("code") == "turn_required", unnamed.text
    assert len(stack.items(tenant)) == len(held)


def test_chat_makes_a_cover_and_columns_and_sets_two_parts_side_by_side(stack: Stack, tenant: str) -> None:
    doc, cash = _made(stack, tenant)
    cover = {"op": "insert", "after": "start", "piece": {"kind": "cover", "title": "Annual review"}}
    empty: dict[str, Any] = {"kind": "columns", "parts": [[], []]}
    block = {"op": "insert", "after": cash, "ref": "side", "piece": empty}
    other = stack.stored(tenant, doc)["pieces"][0]["id"]
    moves = [
        {"op": "move", "id": part, "after": "start", "parent": "side", "column": column}
        for column, part in enumerate((cash, other))
    ]
    done = stack.call(tenant, "edit_document", _edit(doc, 1, cover, block, *moves))
    assert done.ok, done.text
    held = stack.stored(tenant, doc)["pieces"]
    beside = next(p["id"] for p in held if p["kind"] == "columns")
    assert held[0]["kind"] == "cover"
    assert [(p["id"], p.get("column")) for p in held if p.get("parent") == beside] == [(cash, 0), (other, 1)]


def test_an_edit_is_held_to_the_part_the_run_names_in_that_document_only(stack: Stack, tenant: str) -> None:
    doc, cash = _made(stack, tenant)
    other, _ = _made(stack, tenant)
    head, elsewhere = (stack.stored(tenant, d)["pieces"][0]["id"] for d in (doc, other))
    only = {"documentId": doc, "pieces": [cash]}
    wider = stack.call(tenant, "edit_document", _edit(doc, 1, _reword(head)), only=only)
    assert not wider.ok and wider.said.get("code") == "outside_choice", wider.text
    assert head in wider.said["error"] and "Nothing was saved" in wider.said["error"], wider.text
    within = stack.call(tenant, "edit_document", _edit(doc, 1, _reword(cash)), only=only, step=2)
    assert within.ok, within.text
    free = stack.call(tenant, "edit_document", _edit(other, 1, _reword(elsewhere)), only=only, step=3)
    assert free.ok, free.text
    added = {"op": "insert", "after": head, "piece": {"kind": "text", "text": "Higher up."}}
    after = {"documentId": doc, "after": cash}
    moved = stack.call(tenant, "edit_document", _edit(doc, 2, added), only=after, step=4)
    assert not moved.ok and moved.said.get("code") == "outside_choice", moved.text
    # An answer to "which one?": the whole of the document taken, and none of the one offered and left.
    taken = {"documentId": doc, "notDocuments": [other]}
    left = stack.call(tenant, "edit_document", _edit(other, 2, _reword(elsewhere)), only=taken, step=5)
    assert not left.ok and left.said.get("code") == "outside_choice", left.text
    whole = stack.call(tenant, "edit_document", _edit(doc, 2, _reword(head)), only=taken, step=6)
    assert whole.ok, whole.text


def test_the_same_edit_sent_twice_in_one_reply_is_applied_once(stack: Stack, tenant: str) -> None:
    """D2. A model answered with the same block twice; the second call is another step with another key. An insert is
    the edit that shows it: a second one would put a second table in."""
    doc, cash = _made(stack, tenant)
    table = {"kind": "table", "columns": ["Fund", "Fee"], "rows": [["Growth", "0.4%"]]}
    asked = _edit(doc, 1, {"op": "insert", "after": cash, "piece": table})
    first = stack.call(tenant, "edit_document", asked)
    again = stack.call(tenant, "edit_document", asked, step=2)
    assert first.ok and again.ok, (first.text, again.text)
    kept = stack.stored(tenant, doc)
    assert [p["kind"] for p in kept["pieces"]] == ["heading", "text", "table", "heading", "text"], kept["pieces"]
    assert (first.said["revision"], again.said["revision"], kept["revision"]) == (2, 2, 2)
    assert first.said["pieces"] == again.said["pieces"] == [kept["pieces"][2]], (first.text, again.text)


def test_an_edit_refused_for_a_piece_changed_meanwhile_carries_what_the_agent_needs_to_go_on(
    stack: Stack, tenant: str
) -> None:
    """D3. The person typed in the piece after the agent read it. The refusal holds the piece as it is now and the
    revision to write from, and nothing of the agent's edit is stored."""
    doc, cash = _made(stack, tenant)
    typed = stack.typed(tenant, doc, {"op": "replaceText", "id": cash, "find": "12%", "with": "14%, as typed,"}, base=1)
    as_typed = "Cash is 14%, as typed, of the portfolio."
    refused = stack.call(tenant, "edit_document", _edit(doc, 1, _reword(cash)))
    assert not refused.ok, refused.text
    now = refused.holding("pieces")
    assert refused.said.get("code") == "stale_piece", refused.text
    assert now["revision"] == typed["revision"], refused.text
    assert [(p["id"], p["text"]) for p in now["pieces"]] == [(cash, as_typed)], refused.text
    kept = stack.stored(tenant, doc)
    assert (kept["revision"], texts(kept)[cash]) == (typed["revision"], as_typed)
    again = stack.call(tenant, "edit_document", _edit(doc, now["revision"], _reword(cash)), step=2)
    assert again.ok, again.text
    assert texts(stack.stored(tenant, doc))[cash] == CASH


def test_a_refused_edit_of_a_long_item_still_gives_the_part_it_named(stack: Stack, tenant: str) -> None:
    """D4. A person rewrote every paragraph, so the refusal has far more to say than an answer holds."""
    paragraphs = [{"kind": "text", "text": f"Para {n:04}."} for n in range(900)]
    item = stack.item(tenant, pieces=paragraphs)
    ids = [x["id"] for x in item["pieces"]]
    stack.typed(tenant, item["id"], *(_reword(i, f"Typed {n:04}.") for n, i in enumerate(ids)), base=1)

    refused = stack.call(tenant, "edit_document", _edit(item["id"], 1, _reword(ids[-1])))

    assert not refused.ok and refused.said.get("code") == "stale_piece", refused.text[:300]
    assert "Typed 0899." in refused.text, refused.text[:600]


def test_an_operation_files_refuses_is_told_with_its_reason_and_nothing_is_saved(stack: Stack, tenant: str) -> None:
    """D4. The words to change are not in the piece. Files says which operation, on which piece, and why; the agent is
    told the same, and the same operation with the words that are there is saved."""
    doc, cash = _made(stack, tenant)
    wrong = {"op": "replaceText", "id": cash, "find": "Cash is 99%", "with": "Cash is 3%"}
    why = stack.unsaved(tenant, doc, wrong, base=1)["details"]["reason"]
    refused = stack.call(tenant, "edit_document", _edit(doc, 1, wrong))
    assert not refused.ok, refused.text
    assert why in refused.text and cash in refused.text, refused.text
    kept = stack.stored(tenant, doc)
    assert (kept["revision"], texts(kept)[cash]) == (1, WAS)
    right = {**wrong, "find": "Cash is 12%"}
    saved = stack.call(tenant, "edit_document", _edit(doc, 1, right), step=2)
    assert saved.ok, saved.text
    assert texts(stack.stored(tenant, doc))[cash] == "Cash is 3% of the portfolio."


def test_nothing_is_made_read_or_written_with_no_person_behind_the_call(stack: Stack, tenant: str) -> None:
    """D5. A schedule's run names nobody. Each tool says so, and Files is not asked."""
    doc, cash = _made(stack, tenant)
    calls: list[tuple[str, dict[str, Any]]] = [
        ("create_document", _create("Second")),
        ("view_document", {"id": doc}),
        ("edit_document", _edit(doc, 1, _reword(cash))),
    ]
    stack.edge.sent.clear()
    for step, (tool, arguments) in enumerate(calls, 1):
        answer = stack.call(tenant, tool, arguments, who=None, step=step)
        assert not answer.ok and answer.said.get("code") == "acting_for_required", (tool, answer.text)
        assert "person" in answer.text and WAS not in answer.text, (tool, answer.text)
    assert stack.edge.asked == [], "files-service is asked for a call with nobody behind it"
    assert stack.stored(tenant, doc)["revision"] == 1
    assert [x["id"] for x in stack.items(tenant)] == [doc]


def test_a_long_item_is_answered_as_an_outline_of_a_fixed_size_that_says_how_to_read_the_rest(
    stack: Stack, tenant: str
) -> None:
    """D6. The item has more pieces than one answer lists. No answer is longer than the limit; each lists pieces in
    order with their id, kind, size and first words and none of them whole; one that stops early says to ask again
    with `after`, and asked so the outline goes on to the last piece. A piece named is given whole."""
    paragraphs = [{"kind": "text", "text": f"Para {n:04d}. " + "Zq7 holds the fee. " * 5} for n in range(1200)]
    item = stack.item(tenant, pieces=paragraphs)
    doc, ids = item["id"], [p["id"] for p in item["pieces"]]
    whole = {p["id"]: p["text"] for p in item["pieces"]}
    listed: list[dict[str, Any]] = []
    for step in range(1, 81):
        asked = {"id": doc, **({"after": listed[-1]["id"]} if listed else {})}
        answer = stack.call(tenant, "view_document", asked, step=step)
        assert answer.ok, answer.text[:300]
        assert len(answer.text) <= LIMIT, f"an answer of {len(answer.text)} characters"
        assert "Zq7 holds the fee. Zq7 holds the fee. Zq7 holds the fee." not in answer.text, "pieces are given whole"
        page = answer.holding("outline")["outline"]
        assert page, f"an outline that lists nothing after {len(listed)} pieces: {answer.text[:300]}"
        listed += page
        if listed[-1]["id"] == ids[-1]:
            break
        assert re.search(r"\bafter\b", answer.text), "the outline stops early and does not say how to go on"
    assert [e["id"] for e in listed] == ids, f"{len(listed)} of {len(ids)} pieces listed"
    first = listed[0]
    assert first["kind"] == "text" and len(whole[ids[0]]) in first.values(), first
    assert "Para 0000." in json.dumps(first), first

    named = stack.call(tenant, "view_document", {"id": doc, "pieces": [ids[-1], ids[0]]}, step=90)
    assert named.ok, named.text[:300]
    assert {p["id"]: p["text"] for p in named.said["pieces"]} == {i: whole[i] for i in (ids[0], ids[-1])}


def test_a_person_is_written_for_only_with_the_right_to_add_files_and_told_nothing_of_an_item_not_theirs(
    stack: Stack, tenant: str
) -> None:
    """D7. `reader` may open the team's files and make none; `clerk` only chats; the writer holds the same rights in
    their own team as the other team's writer does in theirs. A short item is read whole."""
    doc, cash = _made(stack, tenant)
    theirs, their_cash = _made(stack, tenant, team=OTHER_TEAM, title="Retail plan")
    others = stack.call(tenant, "view_document", {"id": doc}, who="reader")
    assert not others.ok and others.said.get("code") == "not_found", others.text
    read = stack.call(tenant, "view_document", {"id": doc}, step=7)
    assert read.ok and texts(read.holding("pieces")) == texts(stack.stored(tenant, doc)), read.text
    own = stack.call(tenant, "view_document", {"id": theirs}, team=OTHER_TEAM, step=8)
    assert own.ok and "Retail plan" in own.text, own.text

    unwritten = [
        stack.call(tenant, "create_document", _create("Second"), who="reader", step=2),
        stack.call(tenant, "edit_document", _edit(doc, 1, _reword(cash, "Cash is 3%.")), who="reader", step=3),
    ]
    for answer in unwritten:
        assert not answer.ok and answer.said.get("code") == "role_required", answer.text
        assert "documents" in answer.text, answer.text

    untold = [
        stack.call(tenant, "view_document", {"id": doc}, who="clerk", step=4),
        stack.call(tenant, "edit_document", _edit(doc, 1, _reword(cash, "Cash is 3%.")), who="clerk", step=5),
        stack.call(tenant, "view_document", {"id": theirs}, step=6),
        stack.call(tenant, "edit_document", _edit(theirs, 1, _reword(their_cash, "Cash is 3%.")), step=7),
    ]
    for answer in untold:
        assert not answer.ok, answer.text
        assert not {"title", "revision", "outline", "pieces"} & set(answer.said), answer.text
        for told in ("Annual review", "Retail plan", "12%", "March"):
            assert told not in answer.text, answer.text

    assert [x["id"] for x in stack.items(tenant)] == [doc]
    assert texts(stack.stored(tenant, doc))[cash] == WAS
    assert texts(stack.stored(tenant, theirs, team=OTHER_TEAM))[their_cash] == WAS


def test_the_three_tools_replace_the_old_ones_and_state_arguments_a_model_can_fill(stack: Stack, tenant: str) -> None:
    """D8. A new team's tools, as an agent is granted them. Each argument is described, the kinds of piece and the
    operations are named where they are asked for, nothing the server sets is an argument, and a call that leaves a
    required one out is told which."""
    tools = stack.tools(tenant)
    assert not {"start_document", "write_section", "read_section"} & set(tools), sorted(tools)
    required = {
        "create_document": ["title"],
        "view_document": ["id"],
        "edit_document": ["id", "baseRevision"],
    }
    assert set(required) <= set(tools), sorted(tools)
    for tool, fields in required.items():
        schema = tools[tool]["inputSchema"]
        assert sorted(schema["required"]) == sorted(fields), (tool, schema)
        assert all(p.get("description") for p in schema["properties"].values()), (tool, schema)
        assert not set(CLAIMED) & set(schema["properties"]), (tool, schema)
    assert tools["create_document"]["inputSchema"]["properties"]["kind"]["enum"] == ["document", "deck", "sheet"]
    assert {"pieces", "sources"} <= set(tools["create_document"]["inputSchema"]["properties"])
    assert {"pieces"} <= set(tools["view_document"]["inputSchema"]["properties"])
    assert {"sources"} <= set(tools["edit_document"]["inputSchema"]["properties"])
    kinds = ("heading", "text", "list", "table", "chart", "image", "pageBreak", "slide", "sheet")
    operations = ("insert", "replace", "delete", "move", "replaceText", "setCells", "setPage")
    for tool, words in (("create_document", kinds), ("edit_document", operations)):
        said = json.dumps(tools[tool]["inputSchema"])
        assert [w for w in words if not re.search(rf"\b{w}\b", said)] == [], (tool, said)

    doc, cash = _made(stack, tenant)
    full = {
        "create_document": {"kind": "document", "title": "Second"},
        "view_document": {"id": doc},
        "edit_document": _edit(doc, 1, _reword(cash)),
    }
    step = 0
    for tool, fields in required.items():
        for left_out in fields:
            step += 1
            arguments = {k: v for k, v in full[tool].items() if k != left_out}
            answer = stack.call(tenant, tool, arguments, step=step)
            assert not answer.ok, (tool, left_out, answer.text)
            assert [p["field"] for p in answer.holding("invalid")["invalid"]] == [left_out], (tool, answer.text)
    kept = stack.stored(tenant, doc)
    assert (kept["revision"], [x["id"] for x in stack.items(tenant)]) == (1, [doc])

    foot = {"right": [[{"kind": "text", "text": "Page "}, {"kind": "field", "field": "pageNumber"}]]}
    set_foot = stack.call(tenant, "edit_document", _edit(doc, 1, {"op": "setPage", "page": {"footer": foot}}), step=9)
    assert set_foot.ok and set_foot.said["pieces"][-1]["id"] == "page", set_foot.text
    assert stack.stored(tenant, doc)["page"]["footer"]["right"][0][1]["field"] == "pageNumber"
    # What is there is shown, so a later change can send back what must stay.
    seen = stack.call(tenant, "view_document", {"id": doc}, step=10).said["page"]
    assert (seen["header"], seen["footer"]["right"][0][1]["field"]) == ({}, "pageNumber"), seen


def test_the_file_tools_give_nothing_of_a_written_item(stack: Stack, tenant: str) -> None:
    """F1. Its maker too: a document is read with view_document, which checks who made it."""
    doc, _ = _made(stack, tenant)
    stack.edge.documents.texts[doc] = WAS
    for n, who in enumerate(("writer", "reader", "clerk")):
        for step, (tool, more) in enumerate(FILE_READS, 1):
            got = stack.call(tenant, tool, {"file": doc, **more}, who=who, step=10 * n + step)
            assert not got.ok and WAS not in got.text and "1500" not in got.text, got.text


def test_a_new_item_whose_reply_was_lost_is_one_item_when_it_is_asked_for_again(stack: Stack, tenant: str) -> None:
    """K1. files-service made the item and its reply never came. The tool may ask again itself or tell the agent,
    which asks again at its next step; the turn ends with the one item in hand."""
    stack.edge.lose_replies = 1
    try:
        answer = stack.call(tenant, "create_document", _create())
        if not answer.ok:
            answer = stack.call(tenant, "create_document", _create(), step=2)
        left = stack.edge.lose_replies
    finally:
        stack.edge.lose_replies = 0
    assert answer.ok, answer.text
    assert left == 0, "no reply was lost, so nothing was sent again"
    assert [x["id"] for x in stack.items(tenant)] == [answer.said["id"]]


def test_a_new_item_nobody_heard_back_from_is_told_as_one_that_may_exist(stack: Stack, tenant: str) -> None:
    """K2. The agent's next try is another call and makes another item, so it has to look before it asks again."""
    stack.edge.lose_replies = 2
    try:
        answer = stack.call(tenant, "create_document", _create())
        left = stack.edge.lose_replies
    finally:
        stack.edge.lose_replies = 0
    assert left == 0 and not answer.ok, answer.text
    assert len(stack.items(tenant)) == 1, "the item exists, whatever the agent was told"
    assert re.search(r"\bmay\b", answer.text) and "Files" in answer.text, answer.text


def test_a_second_try_at_a_message_goes_on_in_the_items_the_first_one_made(stack: Stack, tenant: str) -> None:
    """K3. Regenerate answers the same message in a new turn and run, and the model words its titles and pieces
    anew, so the message and the order of the new items say which is meant. The same words sent again are another
    message."""
    first = stack.call(tenant, "create_document", _create(), message="m_ask", nth=1)
    other = stack.call(tenant, "create_document", _create("Cover note"), message="m_ask", nth=2, step=2)
    assert first.ok and other.ok, (first.text, other.text)
    review, note = first.said["id"], other.said["id"]
    assert review != note, "two items made for one message are one"
    outline = [(e["id"], e["kind"]) for e in first.said["outline"]]
    assert [kind for _, kind in outline] == ["heading", "text", "heading", "text"], first.text
    cash = outline[1][0]
    wrote = stack.call(tenant, "edit_document", _edit(review, first.said["revision"], _reword(cash)), step=3)
    assert wrote.ok, wrote.text

    def again(title: str, nth: int, step: int) -> Any:
        anew = {"kind": "document", "title": title, "pieces": [{"kind": "heading", "level": 1, "text": "Fees"}]}
        return stack.call(
            tenant, "create_document", anew, turn="turn_2", run="run_2", message="m_ask", nth=nth, step=step
        )

    found, found_note = again("Annual review 2026", 1, 4), again("Cover letter", 2, 6)
    assert {x["id"] for x in stack.items(tenant)} == {review, note}, (found.text, found_note.text)
    assert found.ok and found_note.ok, (found.text, found_note.text)
    assert (found.said["id"], found_note.said["id"]) == (review, note), "the items changed places"
    now = wrote.said["revision"]
    assert found.said["revision"] == now, found.text
    assert [(e["id"], e["kind"]) for e in found.said["outline"]] == outline, found.text

    newer = _edit(review, found.said["revision"], _reword(cash, "Cash is 17%."))
    went_on = stack.call(tenant, "edit_document", newer, turn="turn_2", run="run_2", step=7)
    assert went_on.ok, went_on.text
    earlier = stack.files(tenant, "GET", f"{WRITTEN}/{review}?revision={now}")
    assert (texts(earlier)[cash], texts(stack.stored(tenant, review))[cash]) == (CASH, "Cash is 17%.")

    same_words = stack.call(tenant, "create_document", _create(), turn="turn_3", run="run_3", message="m_new", nth=1)
    assert same_words.ok and same_words.said["id"] not in (review, note), same_words.text


def test_a_message_whose_item_was_deleted_gets_one_new_item(stack: Stack, tenant: str) -> None:
    """K4. A deleted item keeps its key. Two tries at once, each with its own words, meet in one new item, and so
    does the try after that one is deleted too."""

    def again(n: int) -> Any:
        return stack.call(
            tenant, "create_document", _create(f"Review {n}"), turn=f"turn_{n}", run=f"run_{n}", message="m_ask", nth=1
        )

    gone = [again(1).said["id"]]
    stack.remove(tenant, gone[0])
    with ThreadPoolExecutor(2) as pool:
        both = list(pool.map(again, (2, 3)))
    assert all(a.ok for a in both), [a.text for a in both]
    left = [x["id"] for x in stack.items(tenant)]
    assert len(left) == 1 and left != gone, left
    assert [a.said["id"] for a in both] == left * 2

    gone += left
    stack.remove(tenant, gone[1])
    third = again(4)
    assert third.ok and third.said["id"] not in gone, third.text
    assert [x["id"] for x in stack.items(tenant)] == [third.said["id"]]


def test_an_item_that_cannot_be_read_is_told_as_not_checked_and_no_other_is_made(stack: Stack, tenant: str) -> None:
    """K5. Files says which item the message has, then gives no answer to its read, or a 500."""
    made = stack.call(tenant, "create_document", _create(), message="m_ask", nth=1)
    assert made.ok, made.text
    answers: list[Any] = []
    try:
        for step, status in enumerate((0, 500), 2):
            stack.edge.failed_read = status
            told = stack.call(tenant, "create_document", _create("Review"), message="m_ask", nth=1, step=step)
            answers.append((told.ok, told.said.get("code"), made.said["id"] in told.text))
    finally:
        stack.edge.failed_read = None
    assert [x["id"] for x in stack.items(tenant)] == [made.said["id"]], answers
    assert answers == [(False, "not_checked", True)] * 2, answers


def test_files_takes_a_written_item_from_a_service_only_for_the_person_it_proves_and_no_other_file(
    stack: Stack, tenant: str
) -> None:
    """G1. Each refused call differs in one thing from the call that is allowed, on every route the tools use."""
    own = Settings().service_scopes["tools"]
    doc, cash = _made(stack, tenant)
    stack.typed(tenant, doc, _reword(cash), base=1)
    edit: dict[str, Any] = {"baseRevision": 2, "ops": [_reword(cash, "Cash is 3%.")], "turnId": "turn_9"}
    routes: list[tuple[str, str, Any]] = [
        ("POST", WRITTEN, {"kind": "document", "title": "Second", "turnId": "turn_9", "pieces": PIECES}),
        ("POST", f"{WRITTEN}/{doc}/edits", edit),
        ("GET", f"{WRITTEN}/{doc}", None),
    ]

    def service(team: str = TEAM, scopes: list[str] = own) -> dict[str, str]:
        token = service_token(
            SIGNERS["tools"],
            service="tools",
            audience="files",
            tenant_id=tenant,
            team_id=team,
            scopes=scopes,
        )
        return {"Authorization": f"Bearer {token}"}

    def proof(of: str = tenant, audience: str = "files", act: str = "service:tools") -> dict[str, str]:
        return {"X-Acting-For": person_token("writer", of, TEAM, audience=audience, act=act)}

    def answers(headers: dict[str, str]) -> list[httpx.Response]:
        return [
            httpx.request(method, f"{stack.files_url}{path}", json=body, headers=headers, timeout=30)
            for method, path, body in routes
        ]

    refused = {
        "no person": service(),
        "another team": service(OTHER_TEAM) | proof(),
        "another tenant": service() | proof(of="another-tenant"),
        "a token for another service's routes": service() | proof(audience="tools"),
        "a token another service asked for": service() | proof(act="service:agents"),
        "without the scope": service(scopes=[]) | proof(),
    }
    for why, headers in refused.items():
        said = answers(headers)
        assert {r.status_code for r in said} <= {401, 403}, (why, [r.text for r in said])
        assert not any(CASH in r.text for r in said), why
    assert [x["id"] for x in stack.items(tenant)] == [doc]
    assert texts(stack.stored(tenant, doc))[cash] == CASH
    allowed = answers(service() | proof())
    assert [r.status_code for r in allowed] == [201, 200, 200], [r.text for r in allowed]
    ordinary = httpx.post(
        f"{stack.files_url}/v1/files",
        params={"name": "plan.txt", "purpose": "export", "uploadedBy": email("reader")},
        content=b"Cash plan",
        headers={**service(), "Content-Type": "text/plain"},
        timeout=30,
    )
    assert ordinary.status_code == 403, f"a service that may write items made a file: {ordinary.text}"
    assert ordinary.json()["error"]["code"] == "scope_required", ordinary.text


def test_a_named_fact_is_viewed_with_its_value_and_one_without_a_value_as_missing(stack: Stack, tenant: str) -> None:
    """The text keeps {name}, which an edit sends back; what stands there is told beside it."""
    item = stack.item(tenant, pieces=[{"kind": "text", "text": "Dear {client}, your rate is {rate}."}])
    facts = [
        {"op": "setField", "name": "client", "value": "Alder Street Bakery"},
        {"op": "setField", "name": "rate", "label": "Interest rate"},
    ]
    stack.typed(tenant, item["id"], *facts, base=1)
    seen = stack.call(tenant, "view_document", {"id": item["id"]})
    assert seen.ok, seen.text
    assert seen.said["facts"] == {
        "client": {"value": "Alder Street Bakery"},
        "rate": {"shows": "[Interest rate]", "missing": True, "label": "Interest rate", "type": "text"},
    }, seen.text
    assert texts(seen.said) == {item["pieces"][0]["id"]: "Dear {client}, your rate is {rate}."}


def test_many_missing_facts_are_named_by_the_first_few_and_counted(stack: Stack, tenant: str) -> None:
    names = [f"n{n}" for n in range(50)]
    words = " ".join(f"{{{n}}}" for n in names)
    item = stack.item(tenant, pieces=[{"kind": "text", "text": words}])
    labelled = [{"op": "setField", "name": n, "label": f"{n} " + "x" * 70} for n in names]
    stack.typed(tenant, item["id"], *labelled, base=1)
    seen = stack.call(tenant, "view_document", {"id": item["id"]})
    assert seen.ok, seen.text
    assert (list(seen.said["facts"]), seen.said["missingFacts"]) == (names[:10], 50), seen.text[:600]
    assert texts(seen.said) == {item["pieces"][0]["id"]: words}


def test_the_assistant_sets_a_documents_look_and_sees_it(stack: Stack, tenant: str) -> None:
    item = stack.item(tenant)
    theme = {"textFont": "Arial", "colors": {"brand": "7A1F1F"}}
    edit = {"id": item["id"], "baseRevision": 1, "ops": [{"op": "setTheme", "theme": theme}]}
    saved = stack.call(tenant, "edit_document", edit)
    assert saved.ok, saved.text
    seen = stack.call(tenant, "view_document", {"id": item["id"]})
    assert (seen.said["theme"]["textFont"], seen.said["theme"]["colors"]["brand"]) == ("Arial", "7A1F1F"), seen.text
    asked = stack.call(tenant, "view_document", {"id": item["id"], "pieces": ["theme"]})
    assert asked.ok and asked.said["theme"] == seen.said["theme"], asked.text
    clear = {"id": item["id"], "baseRevision": 2, "ops": [{"op": "setTheme", "theme": None}]}
    cleared = stack.call(tenant, "edit_document", clear, step=2)
    assert cleared.ok, cleared.text
    assert "theme" not in stack.call(tenant, "view_document", {"id": item["id"]}).said


def test_the_outline_of_a_long_document_names_its_covers_words(stack: Stack, tenant: str) -> None:
    front = {"kind": "cover", "label": "Loan proposal", "title": "Second shop", "subtitle": "Alder"}
    front |= {"figures": [["7 years", "To repay"]], "facts": [["Prepared for", "Marisol"]]}
    paragraphs = [{"kind": "text", "text": "Holds the fee. " * 8} for _ in range(400)]
    item = stack.item(tenant, pieces=[front, *paragraphs])
    first = stack.call(tenant, "view_document", {"id": item["id"]}).holding("outline")["outline"][0]
    said = "Loan proposal Second shop Alder 7 years To repay Prepared for Marisol"
    assert (first["kind"], first["starts"]) == ("cover", said[:60])


def test_the_assistant_makes_columns_and_its_outline_says_who_stands_where(stack: Stack, tenant: str) -> None:
    block = {"kind": "columns", "parts": [[{"kind": "text", "text": "Left"}], [{"kind": "text", "text": "Right"}]]}
    made = stack.call(tenant, "create_document", _create(pieces=[block]))
    outline = made.holding("outline")["outline"]
    held = outline[0]["id"]
    assert [(p.get("parent"), p.get("column")) for p in outline] == [(None, None), (held, 0), (held, 1)]
    assert "column" not in outline[0]


def test_which_replies_wrote_a_document_is_answered_for_the_person_asked_for(stack: Stack, tenant: str) -> None:
    """What agents-service asks before a reply that changed a document is replaced: the store says, not the calls."""
    doc, cash = _made(stack, tenant)
    done = stack.call(tenant, "edit_document", _edit(doc, 1, _reword(cash)), turn="turn_7")
    assert done.ok, done.text
    token = service_token(
        SIGNERS["agents"], service="agents", audience="tools", tenant_id=tenant, team_id=TEAM, scopes=["tools:view"]
    )
    caller = {"Authorization": f"Bearer {token}"}
    acting = person_token("writer", tenant, TEAM, audience="tools", act="service:agents")
    url = f"{stack.tools_url}/v1/written-turns"
    asked = {"ids": "turn_7,turn_9"}
    wrote = httpx.get(url, params=asked, headers={**caller, "X-Acting-For": acting}, timeout=30)
    assert wrote.is_success, wrote.text
    assert wrote.json()["data"] == {"turnIds": ["turn_7"]}, wrote.text
    nobody = httpx.get(url, params=asked, headers=caller, timeout=30)
    assert nobody.status_code == 403, nobody.text


def test_an_item_its_person_deleted_is_said_to_be_deleted(stack: Stack, tenant: str) -> None:
    doc, cash = _made(stack, tenant)
    stack.files(tenant, "DELETE", f"{WRITTEN}/{doc}")
    for step, (tool, asked) in enumerate(
        (("view_document", {"id": doc}), ("edit_document", _edit(doc, 1, _reword(cash))))
    ):
        said = stack.call(tenant, tool, asked, step=step + 1)
        assert not said.ok and said.said.get("code") == "item_deleted", said.text
