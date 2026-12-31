"""The Files app's document tools (`create_document`, `view_document`, `edit_document`, `find_templates`,
`save_as_template`): a document,
a deck of slides or a sheet, made of pieces, that an agent makes, from the team's template or from nothing, and edits
for the person asking and that they edit by hand beside the chat.

They call files-service's written item routes as that person, with their acting-for token: files-service decides with
that person's own files.view and files.create and records them as the author. With no person behind the call they do
nothing, and outside a chat turn too: a document is its maker's alone, and what another step answers is kept where
more people look. An item's thread, turn and run come from the call's run context, never from the model. No answer is
longer than ANSWER_LIMIT, so a long item is read as an outline and then piece by piece.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
from collections.abc import Awaitable, Callable, Iterator, Sequence
from dataclasses import dataclass
from itertools import batched
from typing import cast

from ops_agent_kernel.ports import ToolOutcome
from ops_contracts.facts import NAMED
from ops_files_client import FileNotFound, FilesClient, FilesRefused, TemplateRef, WrittenItem
from ops_identity import ActingForTokens, Principal, ServiceUnreachable
from ops_identity.acting_for import refused as acting_for_refused
from ops_service_kit.errors import Forbidden, ServiceUnavailable
from ops_service_kit.http import Json, JsonValue

from .modules.seed import DOCUMENT_TOOL_NAMES

CREATE, VIEW, EDIT, TEMPLATES, SAVE = DOCUMENT_TOOL_NAMES
# The most characters of JSON one answer holds: a long item would otherwise fill the model's context.
ANSWER_LIMIT = 20_000
# Kept free of ANSWER_LIMIT for the notes an answer ends with.
NOTES = 600
# How much of a piece's text an outline shows.
FIRST_WORDS = 60
# How many missing facts an answer names when the facts are too long to tell whole.
MISSING_NAMED = 10
# The replies one read of Files may name.
MAX_TURNS = 50
# How many items one start may have had deleted before it is refused.
MAX_DELETED = 10
# What changes a piece that has no single text to type over; a kind not listed is replaced whole. A heading, a text
# and a shape have one.
REPLACE_PIECE = "replace the whole piece, keeping its {name}s, for"
NO_SINGLE_TEXT = {
    "heading": "",
    "text": "",
    "shape": "",
    "sheet": "use setCells for",
    "table": "replace the whole table",
}
# Told with every list of what is empty.
ONLY_GIVEN = "Fill only what the person said or a source you read holds"
NOT_GIVEN = (
    f"{ONLY_GIVEN}. Leave the rest exactly as it is, brackets included: an empty place is right when nobody gave the "
    "value. Never write 0, a dash, TBD or an estimate in its place. A total or a difference that follows by plain "
    "sums from what they gave counts as given."
)
# The note on page one is the person's to remove: the tool cannot see who asked for it.
NOTE_LEFT = "the note on page one, which the person removes with the “Delete note” button"
NOTE_WHY = (
    "leave the note on page one as it is; the person removes it with the “Delete note” button on the page after "
    "checking the text, so tell them that"
)
# Told after a save that leaves places open, before anything is called missing: a given table was once left out.
LOOK_AGAIN = (
    "Before you reply, look again at the person's message and the sources you read: if they hold figures for one of "
    "these places, make one more edit now (a total or a difference by plain sums counts as given). "
    f"{ONLY_GIVEN}, never 0, a dash or TBD in its place. Only then name the rest, by table and chart name, as missing."
)
# Told after a later save of the same reply, so that it does not go round again.
LAST_LOOK = "Name these, by table and chart name, as missing; do not go round again."
# Told when a save left ops out, over LAST_LOOK: the one more edit that is still wanted.
CORRECT = "One more edit is right for what notSaved names, unless it says not to send it again."
# Told beside the facts of a document that has empty ones.
HOW_TO_FILL = (
    f"toFill lists all that is empty. {NOT_GIVEN} A table given in part keeps [amount] in the cells you do not know. "
    "Send what you have in one edit_document: values for the names in toFill.values, and in ops one replace for each "
    "piece in toFill.places you have something for. Never type over {name} or its [Label], and keep each {name} in a "
    "piece you replace; a table is replaced whole. A table listed with `examples` takes a row for each item the "
    "person gave, more or fewer than it shows, the total row last. A chart needs a figure for every point: with "
    "only the first or last one known, leave it and name it. Then name to the person the tables and charts "
    "still missing."
)
# A table's example rows were once taken for its shape, and most of what was given was left out.
EXAMPLE_ROWS = "these rows are examples: send one for each thing given, more or fewer, the total row last"
# The most saves of one edit, each without the ops the one before was refused for.
MAX_TRIES = 3
# files-service names every op it refused as `ops[n] (op) ...: why`, several joined by "; ".
_REFUSED_OP = re.compile(r"ops\[(\d+)\] \([^)]*\)[^:]*: (.*)", re.DOTALL)
# The most totals that do not add up one answer names.
MAX_CHECKS = 6
# What stands for a number nobody gave, once signs, separators and spaces are taken off.
_STAND_IN = re.compile(r"0*(\.0*)?|-+|\u2013|\u2014|\?+|n/?a|tbd|tbc|unknown|none", re.IGNORECASE)
_AROUND = re.compile(r"usd|us\$|[$\u20ac\u00a3\u00a5%,\s*_]", re.IGNORECASE)
# Ids of others' changes an edit's answer names, so they never crowd out the text.
MAX_OTHERS = 50
# What a start made again for the same message is told beside the item it goes on in.
GOES_ON = (
    "This item exists already: it was made for this same message, and its title and pieces are the ones it has now, "
    "not the ones just sent. Go on in it with edit_document, from this revision, and do not make another for it. What "
    "is written over stays in its older versions."
)
# How many templates one answer lists, and how much of each description, so a team with hundreds is still answered.
MAX_TEMPLATES = 20
DESCRIBED = 200
# The longest search files-service is sent.
MAX_SEARCH = 100
# How many documents whose title holds one title are read to find the one that has it.
MAX_NAMESAKES = 100
# The parts of a piece that can be long, which a piece too long for an answer is cut in.
LONG_PARTS = ("text", "items", "rows", "elements", "cells")


def _is_person(who: Principal | None) -> bool:
    """Whether a person is behind the call. Not the same as `who` being set: an API key is a principal too, and one
    whose rights are not known (tools.ToolCaller.reads_as, a key's code run) is a person with no email."""
    return who is not None and who.kind == "person" and bool(who.email)


@dataclass(frozen=True)
class CallOrigin:
    """Where a call comes from: its own key, and the chat thread and turn and the run its run context names. `act`,
    `message` and `nth` name one new item: the agent, the person's message its reply answers, and which of the new
    items in that reply it is."""

    key: str = ""
    thread: str | None = None
    turn: str | None = None
    run: str | None = None
    act: str | None = None
    message: str | None = None
    nth: int | None = None
    only: Json | None = None

    def held_to(self, item_id: str) -> Json:
        """The limit files-service is sent with an edit of `item_id`: none for any other document, and none when
        the whole of it was taken."""
        if not self.only or self.only.get("document_id") != item_id:
            return {}
        if after := self.only.get("after"):
            return {"onlyAfter": after}
        return {"onlyPieces": pieces} if (pieces := self.only.get("pieces")) else {}

    def left(self, item_id: str) -> bool:
        """Whether the person was offered `item_id` and took another."""
        return item_id in cast(list[str], (self.only or {}).get("not_documents") or [])

    def start_key(self) -> tuple[str, bool]:
        """The Idempotency-Key of a new item, and whether it names the message: the same for every try at the
        message, so Regenerate and Retry find what the first try made. Else it is the call's own, which only the
        same call sent again has."""
        if self.message is None or self.nth is None:
            return f"{CREATE}:{self.key}", False
        named = json.dumps([self.thread, self.message, self.act, self.nth])
        return f"{CREATE}:{hashlib.sha256(named.encode()).hexdigest()}", True

    def written_in(self) -> Json:
        """The turn and run a write records."""
        return {"turnId": self.turn, **({"runId": self.run} if self.run else {})}


class DocumentTools:
    def __init__(self, files: FilesClient, *, people: ActingForTokens | None, wait_s: float | None = None) -> None:
        """`people` makes the acting-for tokens files-service is sent; without it every call is refused. `wait_s` is
        how long one call to it may take, the files endpoint's own timeout when None."""
        self.files, self.people, self.wait_s = files, people, wait_s

    async def wrote(self, turn_ids: Sequence[str], tenant: str, team: str, person: Principal) -> list[str]:
        """Which of the replies `turn_ids` saved a document of `person`'s, as Files holds it."""
        if self.people is None or not _is_person(person):
            raise acting_for_refused("the call names no person")
        token = await self.people.token(tenant_id=tenant, email=person.email, team_id=team)
        found: list[str] = []
        for asked in batched(turn_ids, MAX_TURNS):
            try:
                found += await self.files.written_turns(tenant, team, asked, acting_for=token)
            except (FilesRefused, ServiceUnreachable) as e:
                raise ServiceUnavailable("Files did not say what was changed; try again shortly.") from e
        return found

    async def run(
        self, tool: str, arguments: Json, tenant: str, team: str, *, person: Principal | None, origin: CallOrigin
    ) -> ToolOutcome:
        """One tool, as `person`."""
        if person is None or not _is_person(person):
            return _refusal(
                "acting_for_required",
                "A document is made, read and edited for the person asking, and no person is behind this call.",
            )
        if not origin.turn:
            return _refusal(
                "turn_required", "A document is made, read and edited in a chat turn, and this call names no turn."
            )
        if self.people is None:
            return ToolOutcome(False, {"error": "This tools-service writes no documents: it has no signing key."})
        try:
            token = await self.people.token(tenant_id=tenant, email=person.email, team_id=team)
            if tool == CREATE:
                return await self._create(arguments, tenant, team, token, origin)
            if tool == EDIT:
                return await self._edit(arguments, tenant, team, token, origin)
            if tool == TEMPLATES:
                return await self._templates(arguments, tenant, team, token)
            if tool == SAVE:
                return await self._save_template(arguments, tenant, team, token)
            return await self._view(arguments, tenant, team, token)
        except Forbidden:
            return _refusal("acting_for_refused", "The person asking is not a member of this team any more.")
        except ServiceUnreachable:
            return ToolOutcome(False, {"error": "Files did not answer; send the same call again shortly."})
        except ServiceUnavailable as e:
            return _refusal(e.code, e.message)
        except FileNotFound as e:
            if e.code == "item_deleted":
                return _refusal(e.code, "This document was deleted. The person can bring it back within 30 days.")
            return _refusal("not_found", "The team has no such item, or a file it names was not found.")
        except FilesRefused as e:
            # The details beside the reason: a stale edit's hold the revision and the pieces as they are now, which the
            # agent needs to edit again.
            details = dict(e.details)
            # Every id in the item: thousands of them would leave no room for the text the agent needs.
            details.pop("ids", None)
            if isinstance(others := details.get("others"), list):
                details["others"] = cast("list[JsonValue]", others)[:MAX_OTHERS]
            if isinstance(pieces := details.pop("pieces", None), list):
                named = _named(arguments)
                first = sorted(cast(list[Json], pieces), key=lambda x: x.get("id") not in named)
                details |= _fitted(first, ANSWER_LIMIT - NOTES - _size(details))
            return ToolOutcome(False, {**details, "error": _with_hint(e.message), "code": e.code})

    async def _templates(self, arguments: Json, tenant: str, team: str, token: str) -> ToolOutcome:
        """The team's templates that match, or the first of all of them when none does: a person's own words are
        seldom a template's name."""
        search = str(arguments.get("search") or "").strip()[:MAX_SEARCH]

        async def listed(search: str) -> tuple[list[TemplateRef], int]:
            return await self.files.templates(
                tenant, team, search=search, limit=MAX_TEMPLATES, acting_for=token, timeout=self.wait_s
            )

        found, total = await listed(search)
        note = ""
        if search and not found:
            found, total = await listed("")
            note = f"None matches {search}. "
        if not found:
            note = f"The team has no templates: call {CREATE} without one."
        elif total > len(found):
            note += f"These are {len(found)} of {total}, by name. For another, search for a word of its name."
        elif note:
            note += "These are all the team has."
        rows: list[JsonValue] = [
            {"id": t.id, "name": t.name, "kind": t.kind, "description": t.description[:DESCRIBED]} for t in found
        ]
        return ToolOutcome(True, {"templates": rows, **({"note": note.strip()} if note else {})})

    async def _save_template(self, arguments: Json, tenant: str, team: str, token: str) -> ToolOutcome:
        """The person's own item, named by its title, as a new template of the team. The card they confirm shows what
        was sent, so a title and not an id is taken. files-service decides whether they may publish."""
        name = str(arguments.get("name") or "").strip()
        title = str(arguments.get("document") or "").strip()
        held = await self.files.written_titles(
            tenant, team, search=title[:MAX_SEARCH], limit=MAX_NAMESAKES, acting_for=token, timeout=self.wait_s
        )
        named = [item for item, has in held if has.strip().casefold() == title.casefold()]
        if len(named) != 1:
            if named:
                return _refusal(
                    "several_titled",
                    f"{len(named)} of the person's documents are titled {title}, so it is not clear which. Nothing was "
                    "saved. Ask them to rename one, or to save it from the document's own page.",
                )
            return _refusal(
                "not_found",
                f"The person has no document titled {title}. Nothing was saved. {VIEW} tells a document's title.",
            )
        body: Json = {"name": name, **_given(arguments, "description")}
        try:
            saved = await self.files.save_as_template(
                tenant, team, named[0], body, acting_for=token, timeout=self.wait_s
            )
        except ServiceUnreachable:
            return _refusal(
                "may_exist",
                f"Files did not answer, so the template may already be saved. Look for it with {TEMPLATES} before "
                "trying again.",
            )
        except FilesRefused as e:
            if e.code == "name_taken":
                return _refusal(
                    e.code,
                    f"This team already has a template named {name}. Nothing was saved. Ask the person for another "
                    "name.",
                )
            if e.code == "literal_values":
                places = cast("list[Json]", e.details.get("places") or [])
                typed = ", ".join(dict.fromkeys(str(p.get("label")) for p in places))
                return _refusal(
                    e.code,
                    f"{typed}: still typed in the text, and the whole team would read it. Nothing was saved. Tell the "
                    f"person and offer two ways: change it in the document (with {EDIT}) and save again, or save it "
                    "from the document's own page, where they see each place.",
                )
            raise
        return ToolOutcome(True, {"name": saved.get("name"), "document": title, "savedFor": "this team"})

    async def _create(self, arguments: Json, tenant: str, team: str, token: str, origin: CallOrigin) -> ToolOutcome:
        template = arguments.get("template")
        if not template and not arguments.get("kind"):
            return _refusal("invalid_input", "Send kind, or template to start from one. Nothing was made.")
        start: Json = {"kind": arguments.get("kind"), **_given(arguments, "pieces")}
        if template:
            try:
                start = await self.files.compose_template(
                    tenant, team, str(template), acting_for=token, timeout=self.wait_s
                )
            except FileNotFound:
                return _refusal(
                    "no_template",
                    f"The team has no template {template}. Take an id from {TEMPLATES}. Nothing was made.",
                )
        body: Json = {
            **start,
            "title": arguments.get("title"),
            **_sources(arguments),
            **origin.written_in(),
            **({"threadId": origin.thread} if origin.thread else {}),
        }
        # A start whose reply was lost finds the item it made, and two items of one title made in one turn stay two.
        key, by_message = origin.start_key()

        def said(item: WrittenItem) -> Json:
            if not template:
                return _outline(item)
            # The assistant wrote none of a template's pieces, so it is shown them, with what is left to fill. Its own
            # sent beside the template are left out and not refused: a model refused here may try again without the
            # template, and the person gets a document that is not their team's.
            unused = {"notUsed": f"Your pieces: it starts with the template's. Put what they said in with {EDIT}."}
            return {**_opened(item), **(unused if arguments.get("pieces") else {})}

        async def send(key: str) -> WrittenItem:
            return await self.files.create_written(
                tenant, team, body, acting_for=token, idempotency_key=key, timeout=self.wait_s
            )

        try:
            if not by_message:
                return ToolOutcome(True, said(await _twice(lambda: send(key))))
            # A deleted item keeps its key, so the item after it has the next one: two starts at once meet on it, and a
            # later start passes the deleted ones to the item that is there.
            for n in range(MAX_DELETED + 1):
                at = f"{key}:{n}"
                try:
                    return ToolOutcome(True, said(await _twice(lambda at=at: send(at))))
                except FilesRefused as e:
                    if e.status != 409:
                        raise
                    if e.details.get("deleted") is True:
                        continue
                    if not isinstance(item := e.details.get("documentId"), str):
                        raise
                if (there := await self._made(tenant, team, item, token, said)) is not None:
                    return there
            return _refusal(
                "deleted",
                "Every item made for this message has been deleted. Ask the person to send the message again for a "
                "new one.",
            )
        except ServiceUnreachable:
            # The agent's next start is another call with another key, so it would make a second item.
            return _refusal(
                "may_exist",
                "Files did not answer, so the item may already exist. Look for its title in Files before making "
                "another.",
            )

    async def _made(
        self, tenant: str, team: str, item_id: str, token: str, said: Callable[[WrittenItem], Json]
    ) -> ToolOutcome | None:
        """The item an earlier start for the same message made, read as the person; None when it is deleted. Any other
        failure to read it is answered as such, so no second item is made beside one that is there."""
        try:
            # Asked once: the starts before it and this read share the tool's own time limit.
            item = await self.files.read_written(
                tenant, team, item_id, acting_for=token, timeout=self.wait_s, retries=0
            )
        except FileNotFound:
            return None
        except ServiceUnreachable:
            pass
        except FilesRefused as e:
            if e.status < 500:
                raise
        else:
            return ToolOutcome(True, {**said(item), "note": GOES_ON})
        return ToolOutcome(
            False,
            {
                "error": "An item was already made for this message, and Files could not be asked about it, so nothing "
                "was made. Try again shortly.",
                "code": "not_checked",
                "id": item_id,
            },
        )

    async def _view(self, arguments: Json, tenant: str, team: str, token: str) -> ToolOutcome:
        item = await self.files.read_written(
            tenant, team, str(arguments.get("id") or ""), acting_for=token, timeout=self.wait_s
        )
        head = _open_head(item)
        room = ANSWER_LIMIT - NOTES - _size(head)
        named = cast("list[JsonValue]", arguments.get("pieces") or [])
        if named:
            # Facts and the look are told in every view; naming one asks for nothing more.
            if not (named := [n for n in named if n != "theme" and not str(n).startswith("field.")]):
                return ToolOutcome(True, head)
            held = {str(p["id"]): p for p in _every(item.pieces)}
            wanted = list(dict.fromkeys(str(n) for n in named))
            missing = [n for n in wanted if n not in held][:20]
            if not (found := [held[n] for n in wanted if n in held]):
                return ToolOutcome(False, {"error": "The item has none of these pieces.", "code": "not_found"})
            absent: Json = {"missing": [*missing]} if missing else {}
            return ToolOutcome(True, {**head, **_fitted(found, room - _size(absent)), **absent})
        after = arguments.get("after")
        if after is None:
            return ToolOutcome(True, _opened(item))
        if all(p["id"] != after for p in item.pieces):
            return ToolOutcome(False, {"error": f"The item has no piece {after} in its outline.", "code": "not_found"})
        return ToolOutcome(True, _outline(item, after=str(after), head=head))

    async def _edit(self, arguments: Json, tenant: str, team: str, token: str, origin: CallOrigin) -> ToolOutcome:
        item_id = str(arguments.get("id") or "")
        if origin.left(item_id):
            return _refusal(
                "outside_choice",
                "The person was asked which one they meant and did not take this document. Nothing was saved. "
                "Do not change it.",
            )
        values = arguments.get("values") or {}
        ops = arguments.get("ops") or []
        if not isinstance(values, dict) or not isinstance(ops, list) or not (values or ops):
            return _refusal("invalid_input", "Send values, ops or both. Nothing was saved.")
        values, ops = cast(Json, values), cast("list[Json]", ops)

        async def read() -> WrittenItem:
            return await self.files.read_written(tenant, team, item_id, acting_for=token, timeout=self.wait_s)

        item = None
        # Read before the save only when the call could type over a name or lose one.
        if values or any(op.get("op") in ("replace", "replaceText", "delete", "move") for op in ops):
            try:
                item = await read()
            except FilesRefused as e:
                # The save says why the person may not; it is not sent unchecked when the read merely failed.
                if e.status >= 500:
                    raise
        note = _noted(item) if item is not None else set[str]()
        held = {str(p["id"]): p for p in _every(item.pieces)} if item is not None else {}
        whole = _tied([op for op in ops if str(op.get("id")) not in note])
        left_out: list[str] = []
        not_saved: list[str] = []
        if item is not None:
            if refused := _bad_values(item, values):
                return refused
            ops, faults = _checked(item, values, ops)
            why = [_advice(list(faults.values()))] if faults else []
            if faults and whole:
                return _refusal(
                    "fill_with_values",
                    f"Nothing was saved. Instead: {why[0]}.",
                    toFill=_left(item.to_fill, item.pieces, item.field_info),
                )
            for i, fault in faults.items():
                # A piece whose dropped names are all filled by this call's values needs nothing more.
                done = fault[0] == "lost" and set(fault[1:]) <= set(values)
                what = _advice([fault])
                if done:
                    written = ", ".join(f"{{{name}}}" for name in fault[1:])
                    what = f"kept as it was, the values fill its {written}; do not send it again"
                not_saved.append(f"{_called(held.get(str(ops[i].get('id'))), ops[i])}: {what}")
            ops = [op for i, op in enumerate(ops) if i not in faults]
            ops, left_out, padded = _only_given(item, ops)
            if (left_out or faults) and not (values or ops):
                return _refusal(
                    "fill_with_values",
                    f"Nothing was saved. Instead: {'; '.join([*why, *padded])}.",
                    toFill=_left(item.to_fill, item.pieces, item.field_info),
                )
        sets: list[Json] = [{"op": "setField", "name": name, "value": str(value)} for name, value in values.items()]
        sources = _sources(arguments)
        saved = None
        tries = 0
        while saved is None:
            tries += 1
            body: Json = {
                "baseRevision": arguments.get("baseRevision"),
                "ops": [*sets, *ops],
                **sources,
                **origin.written_in(),
                **origin.held_to(item_id),
            }
            try:
                # files-service applies the same edit of one turn once, so a second try is safe.
                saved = await _twice(
                    lambda body=body: self.files.edit_written(
                        tenant, team, item_id, body, acting_for=token, timeout=self.wait_s
                    )
                )
            except FilesRefused as e:
                if sources and e.code == "validation_failed" and e.message.startswith("sources."):
                    # Where the figures came from cannot be kept; the figures can.
                    not_saved.append(f"the sources: {e.message}")
                    sources = {}
                    continue
                bad: dict[int, str] = {}
                if e.code == "invalid_piece" and not whole and tries < MAX_TRIES:
                    bad = {n - len(sets): reason for n, reason in _refused_ops(e.message).items()}
                # The rest is sent again only when every refusal is an op's own and something is left to save.
                if bad and min(bad) >= 0 and max(bad) < len(ops) and (sets or len(bad) < len(ops)):
                    not_saved += [f"{_called(held.get(str(ops[i].get('id'))), ops[i])}: {r}" for i, r in bad.items()]
                    ops = [op for i, op in enumerate(ops) if i not in bad]
                    continue
                # A refused call says what is left too; the refusal stands when the item cannot be read.
                with contextlib.suppress(FilesRefused, ServiceUnreachable):
                    now = item or await read()
                    e.details["toFill"] = _left(now.to_fill, now.pieces, now.field_info)
                raise
        head: Json = {"id": item_id, "revision": saved.revision, "version": saved.version}
        if totals := _short_totals(saved.pieces):
            head["check"] = {
                "say": "A total does not match its rows. Add the missing rows, or tell the person.",
                "totals": [*totals],
            }
        if saved.others:
            # What other saves changed since the agent last read: it holds the old text of these.
            head["others"] = [*saved.others[:MAX_OTHERS]]
        if saved.to_fill is not None:
            # A table's headings and a chart's series are read from the item as it now is.
            pieces: Sequence[object] = ()
            known: dict[str, Json] = {}
            with contextlib.suppress(FilesRefused, ServiceUnreachable):
                now = await read()
                pieces, known = now.pieces, now.field_info
            head["toFill"] = _left(saved.to_fill, pieces, known)
            entries = cast("list[Json]", saved.to_fill.get("items") or [])
            if any(entry.get("kind") != "note" for entry in entries):
                # One reply's saves keep one version, so a version already there before this save was its own.
                again = item is not None and item.version == saved.version
                head["toFill"]["say"] = (
                    f"{head['toFill']['count']} still to fill; do not say the document is filled in. "
                    f"{LAST_LOOK if again else LOOK_AGAIN}"
                )
        if left_out:
            head["leftAsWas"] = [*left_out]
            if left := cast("Json | None", head.get("toFill")):
                left["say"] = f"{left['say']} Left as they were: {', '.join(left_out)}; do not say you filled them."
        if not_saved:
            head["notSaved"] = [*not_saved]
            if left := cast("Json | None", head.get("toFill")):
                left["say"] = f"{left['say']} The rest was saved. {CORRECT}"
        return ToolOutcome(True, {**head, **_fitted(saved.pieces, ANSWER_LIMIT - NOTES - _size(head))})


def _refusal(code: str, error: str, **details: JsonValue) -> ToolOutcome:
    return ToolOutcome(False, {"error": error, "code": code, **details})


def _names(value: object) -> set[str]:
    """Every `{name}` written anywhere in `value`."""
    if isinstance(value, str):
        return {found[1] for found in NAMED.finditer(value) if found[1]}
    held = cast("object", list(cast(Json, value).values()) if isinstance(value, dict) else value)
    if not isinstance(held, list):
        return set()
    return {name for part in cast("list[object]", held) for name in _names(part)}


def _bad_values(item: WrittenItem, values: Json) -> ToolOutcome | None:
    """The refusal for values that would make a fact nobody sees, or are no text."""
    known = item.field_info
    if unknown := [name for name in values if name not in known]:
        said = f"This document has no fact named {', '.join(unknown)}. Its names are: {', '.join(known) or 'none'}. "
        code, error = "unknown_fact", f"{said}Nothing was saved."
    elif bad := [n for n, v in values.items() if isinstance(v, bool) or not isinstance(v, str | int | float)]:
        said = f"Give {', '.join(bad)} in values as text; setField with value null takes a fact away. "
        code, error = "invalid_input", f"{said}Nothing was saved."
    else:
        return None
    return _refusal(code, error, toFill=_left(item.to_fill, item.pieces, item.field_info))


# Why one op cannot be saved: ("typed", name), ("whole", how, piece id) or ("lost", name, ...).
Fault = tuple[str, ...]


def _checked(item: WrittenItem, values: Json, ops: list[Json]) -> tuple[list[Json], dict[int, Fault]]:
    """`ops`, with words put into a list of facts by `replaceText` sent as the piece replaced, and by its place each op
    that would type over a name, lose one, or write into a piece with no single text."""
    known = item.field_info
    empty = {name for name, fact in known.items() if fact.get("missing")}
    shown = {f"{{{name}}}": name for name in known}
    shown |= {f"[{known[name].get('label') or name}]": name for name in empty}
    held = {str(p["id"]): p for p in _every(item.pieces)}
    note = _noted(item)
    ids = [str(op.get("id")) for op in ops]
    sent, faults = list(ops), dict[int, Fault]()
    for i, op in enumerate(ops):
        kind, piece_id = op.get("op"), ids[i]
        old = held.get(piece_id)
        # What is sent for the note is left out whole (_only_given), so nothing in it can be typed over or lost.
        if kind in ("replace", "replaceText") and piece_id in note:
            continue
        new = op.get("piece")
        if kind == "replaceText":
            find = str(op.get("find") or "")
            if name := shown.get(find.strip()):
                faults[i] = ("typed", name)
                continue
            # A second op on the piece would be written over, so only a lone one is turned into a replace.
            if old is not None and ids.count(piece_id) == 1 and (new := _put_in(old, find, str(op.get("with")))):
                sent[i] = {"op": "replace", "id": piece_id, "piece": new}
            elif old is not None and (how := NO_SINGLE_TEXT.get(str(old.get("kind")), REPLACE_PIECE)):
                faults[i] = ("whole", how, piece_id)
                continue
            else:
                if lost := (_names(find) - _names(op.get("with"))) & empty:
                    faults[i] = ("lost", *sorted(lost))
                continue
        elif kind != "replace" or old is None:
            continue
        if lost := (_names(old) - _names(new)) & empty:
            faults[i] = ("lost", *sorted(lost))
    return sent, faults


# What files-service sets on a piece itself, so a replacement does not carry it.
_PLACED = ("id", "origin", "sources", "parent", "column", "toConfirm")


def _put_in(old: Json, find: str, words: str) -> Json | None:
    """The list of facts `old` with the one place `find` stands become `words`; None for any other piece, or when
    `find` does not stand exactly once."""
    rows = cast("list[list[str]]", old.get("rows") or [])
    if old.get("kind") != "facts" or not find or sum(cell.count(find) for row in rows for cell in row) != 1:
        return None
    piece: Json = {k: v for k, v in old.items() if k not in _PLACED}
    piece["rows"] = [[cell.replace(find, words) for cell in row] for row in rows]
    return piece


def _advice(faults: list[Fault]) -> str:
    """What to change, each way said once with every name or piece it is for."""
    typed = dict.fromkeys(f[1] for f in faults if f[0] == "typed")
    whole: dict[str, dict[str, None]] = {}
    for fault in faults:
        if fault[0] == "whole":
            whole.setdefault(fault[1], {})[fault[2]] = None
    lost = {name for f in faults if f[0] == "lost" for name in f[1:]}
    say: list[str] = []
    if typed:
        say.append(f"use values for {', '.join(typed)}: a fact is filled by name, not typed over")
    say += [f"{how} {', '.join(ids)}" for how, ids in whole.items()]
    if lost:
        written = ", ".join(f"{{{name}}}" for name in sorted(lost))
        say.append(f"keep {written} in the text and fill it with values, or it can never be filled")
    return "; ".join(say)


def _tied(ops: list[Json]) -> bool:
    """Whether an op may stand on another of the call: one adds, moves or takes away a piece, or two write one."""
    ids = [str(op["id"]) for op in ops if "id" in op]
    return any(op.get("op") in ("insert", "delete", "move") for op in ops) or len(ids) > len(set(ids))


def _called(piece: Json | None, op: Json) -> str:
    """A piece as a person would name it: its title, a list of facts by its first label, else its words or kind."""
    if piece is None:
        return f"{op.get('op')} of {op.get('id') or 'a piece'}"
    rows = cast("list[list[str]]", piece.get("rows") or [])
    label = rows[0][0] if piece.get("kind") == "facts" and rows and rows[0] else ""
    return str(piece.get("title") or label or str(piece.get("text") or "")[:40] or piece.get("kind"))


def _refused_ops(message: str) -> dict[int, str]:
    """Each op a refusal of files-service names, by its place in the call, with why."""
    found: dict[int, str] = {}
    for part in re.split(r"; (?=ops\[)", message):
        if named := _REFUSED_OP.match(part):
            found[int(named[1])] = _with_hint(named[2].replace(", so nothing in this call was saved", ""))
    return found


def _with_hint(error: str) -> str:
    """`error`, with what to change where the words of files-service do not say it."""
    hint = ". Give one category for each value" if "values and the chart has" in error else ""
    return f"{error}{hint}"


def _noted(item: WrittenItem) -> set[str]:
    """The ids of the parts that hold the note on page one."""
    return {
        str(piece_id)
        for entry in cast("list[Json]", item.to_fill.get("items") or [])
        if entry.get("kind") == "note"
        for piece_id in cast("list[str]", entry.get("pieceIds") or [])
    }


def _only_given(item: WrittenItem, ops: list[Json]) -> tuple[list[Json], list[str], list[str]]:
    """`ops` without what only pads an empty table or chart, or rewords the note, so that the rest of the call is
    saved: the ops to send, the names of what is left as it was, and why, for a call with nothing else in it."""
    held = {str(p["id"]): p for p in _every(item.pieces)}
    note = _noted(item)
    tables = {
        str(entry.get("pieceId")): str(entry["table"])
        for entry in cast("list[Json]", item.to_fill.get("items") or [])
        if entry.get("table")
    }
    kept: list[Json] = []
    names: dict[str, None] = {}
    why: dict[str, None] = {}
    copied = _copied(held, ops)
    for op in ops:
        kind, piece_id = op.get("op"), str(op.get("id"))
        if kind in ("replace", "replaceText", "delete", "move") and piece_id in note:
            names[NOTE_LEFT] = None
            why[NOTE_WHY] = None
            continue
        old, new = held.get(piece_id), op.get("piece")
        if kind != "replace" or old is None or not isinstance(new, dict):
            kept.append(op)
            continue
        if _undrawn(old):
            missing = _figures_missing(cast(Json, new))
            if missing is None and piece_id in copied:
                missing = " (the same figures were sent for another chart)"
            if missing is not None:
                title = str(old.get("title") or "a chart")
                names[title + missing] = None
                why[f"leave the chart {title!r} as it is until its figures are given{missing}"] = None
                continue
        elif old.get("kind") == "table":
            rows, padded, real = _rows_given(old, cast(Json, new))
            if padded:
                name = tables.get(piece_id) or str(cast("list[str]", old.get("columns") or [""])[0])
                names[name] = None
                why[
                    f"leave the rows {', '.join(padded)} of the table {name!r} as they were, brackets included, "
                    "since 0 or a stand-in is no figure anybody gave"
                ] = None
                if not real:
                    continue
                # Without its own list of places, those of the rows put back are carried over.
                piece: Json = {k: v for k, v in cast(Json, new).items() if k != "toConfirm"}
                piece["rows"] = rows
                kept.append({**op, "piece": cast("JsonValue", piece)})
                continue
        kept.append(op)
    return kept, list(names), list(why)


def _stands_in(value: object) -> bool:
    """Whether `value` is a blank, a zero or a word for a number nobody gave."""
    return bool(_STAND_IN.fullmatch(_AROUND.sub("", "" if value is None else str(value))))


def _undrawn(piece: Json) -> bool:
    return piece.get("kind") == "chart" and not piece.get("categories")


def _copied(held: dict[str, Json], ops: list[Json]) -> set[str]:
    """The empty charts of one call given the very same figures as another empty one. Two charts show two things, so
    these are figures of something else, and a chart that holds them is no longer asked for."""
    by_figures: dict[str, set[str]] = {}
    for op in ops:
        piece_id, new = str(op.get("id")), op.get("piece")
        if op.get("op") == "replace" and isinstance(new, dict) and _undrawn(held.get(piece_id, {})):
            series = cast("list[Json]", cast(Json, new).get("series") or [])
            by_figures.setdefault(json.dumps([s.get("values") for s in series]), set()).add(piece_id)
    return {piece_id for same in by_figures.values() if len(same) > 1 for piece_id in same}


def _figures_missing(chart: Json) -> str | None:
    """None when a chart given for one with no figures brings them: categories, and no series with nothing or with
    more than one zero (one stays, since a balance ends at 0). Otherwise what its name is told with."""
    series = [cast("list[object]", s.get("values") or []) for s in cast("list[Json]", chart.get("series") or [])]
    zeros = [sum(map(_stands_in, values)) for values in series]
    if chart.get("categories") and series and all(n < 2 and n < len(v) for n, v in zip(zeros, series, strict=True)):
        short = chart.get("type") == "line" and all(len(v) < 2 for v in series)
        return " (a line needs two points or more)" if short else None
    if all(n == len(v) for n, v in zip(zeros, series, strict=True)):
        return ""
    return " (two or more zeros are typed in the chart itself)"


def _rows_given(old: Json, new: Json) -> tuple[list[JsonValue], list[str], bool]:
    """The rows to save where `new` replaces the table `old`, the names of those that only padded empty figures, and
    whether any row brings a figure. A padded row goes back as it was; where the table's length changed, so that rows
    cannot be matched one to one, it is left out. A zero or a blank beside real figures stays, unless the row had no
    figure and more than half of what it is given now is such: then those cells go back to their places."""
    entries = cast("list[str]", old.get("toConfirm") or [])
    before = cast("list[list[str]]", old.get("rows") or [])
    sent = cast("list[JsonValue]", new.get("rows") or [])

    def open_(cell: str) -> bool:
        return any(entry in cell for entry in entries)

    # The columns that had empty figures; the first holds each row's name.
    columns = {j for row in before for j, cell in enumerate(row) if j and open_(cell)}
    matched = len(sent) == len(before)
    rows: list[JsonValue] = []
    padded: list[str] = []
    real = False
    for i, row in enumerate(sent):
        cells = [str(c) for c in cast("list[object]", row)] if isinstance(row, list) else []
        was = before[i] if matched else None
        at = [j for j in columns if j < len(cells) and (was is None or (j < len(was) and open_(was[j])))]
        if not at and was and cells and open_(was[0]):
            at = [0]
        given = [cells[j] for j in at if "[" not in cells[j]]
        empty = [j for j in at if "[" not in cells[j] and _stands_in(cells[j])]
        name = (cells[0] if cells and "[" not in cells[0] else "") or f"row {i + 1}"
        back: JsonValue = row
        if len(empty) < len(given):
            real = True
            unfilled = was is not None and all(open_(was[j]) for j in columns if j < len(was))
            if was is not None and unfilled and 2 * len(empty) > len(at):
                padded.append(name)
                back = [was[j] if j in empty else cell for j, cell in enumerate(cells)]
        elif given:
            padded.append(name)
            if was is not None:
                rows.append([*was])
            continue
        rows.append(back)
    return rows, padded, real


def _number(cell: str) -> float | None:
    """The number a cell shows, its signs and separators taken off; None for anything else."""
    words = _AROUND.sub("", cell)
    if words.startswith("(") and words.endswith(")"):
        words = f"-{words[1:-1]}"
    try:
        return float(words)
    except ValueError:
        return None


def _short_totals(pieces: Sequence[object]) -> list[Json]:
    """Each column of a table with a total row whose total is not what its rows come to: their sum, the first less the
    rest, or the last one (a balance), with 1 a row allowed for rounding. A column with a cell that is no number is not
    judged."""
    found: list[Json] = []
    for piece in _every(cast("list[Json]", pieces)):
        rows = cast("list[list[str]]", piece.get("rows") or [])
        if piece.get("kind") != "table" or not cast("Json", piece.get("attrs") or {}).get("totalRow") or len(rows) < 2:
            continue
        columns = cast("list[str]", piece.get("columns") or [])
        for at in range(1, len(columns)):
            cells = [row[at] if at < len(row) else "" for row in rows]
            numbers = [n for cell in cells if (n := _number(cell)) is not None]
            if len(numbers) < len(cells):
                continue
            *body, total = numbers
            fits = (sum(body), body[0] - sum(body[1:]), body[-1])
            if all(abs(total - made) > len(body) for made in fits):
                found.append(
                    {
                        "table": str(piece.get("title") or columns[0]),
                        "column": columns[at],
                        "rowsAddUpTo": f"{sum(body):,.0f}",
                        "total": cells[-1],
                    }
                )
    return found[:MAX_CHECKS]


def _left(to_fill: Json, pieces: Sequence[object], known: dict[str, Json]) -> Json:
    """What is still empty, as files-service counts it (`toFill`), each with what fills it: `values` by name, `places`
    by the piece to replace. The assistant says no more than is so, and fills all of it in one edit."""
    items = cast("list[Json]", to_fill.get("items") or [])
    held = {str(p["id"]): p for p in _every(cast("list[Json]", pieces))}
    count = int(cast(int, to_fill.get("count", len(items))))
    say = "Nothing is left to fill."
    if count:
        say = (
            f"{count} still to fill; do not say the document is filled in. {ONLY_GIVEN}, never 0, a dash or TBD in "
            "its place; tell them by table and chart name what is missing."
        )
    values: Json = {}
    places: list[JsonValue] = []
    room = ANSWER_LIMIT // 4
    more = 0
    for item in items:
        name, entry = str(item.get("name") or ""), _place(item, held)
        asked = _asked(str(item.get("words") or name), str((known.get(name) or {}).get("hint") or ""))
        room -= _size({name: asked} if entry is None else entry)
        if room < 0:
            more += 1
        elif entry is None:
            values[name] = asked
        else:
            places.append(entry)
    out: Json = {"count": count, "say": say}
    if values:
        out["values"] = values
    if places:
        out["places"] = places
    if more:
        out["more"] = more
    return out


def _asked(label: str, hint: str) -> str:
    """A fact's label with its hint, which says in what words its value fits the sentences that print it."""
    said = label[:FIRST_WORDS]
    if not hint:
        return said
    if hint.startswith("For example"):
        return f"{said}, f{hint[1:FIRST_WORDS]}"
    return f"{said}. {hint[:FIRST_WORDS]}"


def _place(item: Json, held: dict[str, Json]) -> Json | None:
    """How to fill one entry of `toFill` that is not a named value."""
    kind, words = item.get("kind"), str(item.get("words") or "")[:FIRST_WORDS]
    piece_id = str(item.get("pieceId") or "")
    piece = held.get(piece_id) or {}
    if kind == "note":
        return {"note": item.get("pieceIds"), "leave": "as it is; the person removes it with “Delete note”"}
    if kind == "figures":
        series = ", ".join(str(s.get("name")) for s in cast("list[Json]", piece.get("series") or []))
        return {"replace": piece_id, "chart": words, "needs": f"categories, and values for {series or 'each series'}"}
    if kind != "place":
        return None
    if piece.get("kind") == "table":
        columns = cast("list[str]", piece.get("columns") or [])
        entries = cast("list[str]", piece.get("toConfirm") or [])
        rows: list[JsonValue] = []
        for n, row in enumerate(cast("list[list[str]]", piece.get("rows") or []), 1):
            if empty := [c for c, cell in zip(columns, row, strict=False) if any(e in cell for e in entries)]:
                rows.append(f"{n} {row[0][:40]}: {', '.join(empty)}")
        if rows:
            out: Json = {"replace": piece_id, "table": str(item.get("table") or columns[0]), "rows": rows}
            # How many rows there are is not known where the first column is still to name, or where the rows are
            # added up: named or not, the ones the template drew are examples.
            drawn = cast("list[list[str]]", piece.get("rows"))
            summed = cast("Json", piece.get("attrs") or {}).get("totalRow") and drawn[-1][0].lower().startswith("total")
            if summed or any(row and any(e in row[0] for e in entries) for row in drawn):
                out["examples"] = EXAMPLE_ROWS
            return out
    return {"replace": piece_id, "text": words}


def _named(arguments: Json) -> set[str]:
    """The ids the call's operations name."""
    ops = arguments.get("ops")
    if not isinstance(ops, list):
        return set()
    sent = cast(list[Json], ops)
    facts = {f"field.{op['name']}" for op in sent if op.get("op") == "setField" and "name" in op}
    look = {"theme" for op in sent if op.get("op") == "setTheme"}
    return {str(op["id"]) for op in sent if "id" in op} | facts | look


def _given(arguments: Json, *names: str) -> Json:
    return {n: arguments[n] for n in names if arguments.get(n) is not None}


def _sources(arguments: Json) -> Json:
    """The sources given, as files-service takes them. A read shows each with the pieces it was given for and why it
    cannot be opened, which a save works out itself, so a source sent back as it was read is kept."""
    sent = arguments.get("sources")
    if not isinstance(sent, list):
        return _given(arguments, "sources")
    shown = ("pieces", "unavailable")
    return {
        "sources": [
            {k: v for k, v in source.items() if k not in shown} if isinstance(source, dict) else source
            for source in sent
        ]
    }


def _size(value: object) -> int:
    """How many characters `value` takes in an answer."""
    return len(json.dumps(value, ensure_ascii=False))


def _head(item: WrittenItem) -> Json:
    return {
        "id": item.id,
        "kind": item.kind,
        "title": item.title,
        "revision": item.revision,
        "version": item.version,
    }


def _running(item: WrittenItem) -> Json:
    """A document's header and footer as `page`: an assistant that sets one replaces it, so it is shown what
    is there, a picture among it. A side with nothing on it is left out."""
    if item.kind != "document" or item.page is None:
        return {}
    page: Json = {}
    names = ["header", "footer"]
    if item.page.get("differentFirstPage"):
        page["differentFirstPage"] = True
        names += ["firstHeader", "firstFooter"]
    for name in names:
        zone = cast(Json, item.page.get(name) or {})
        page[name] = {side: lines for side, lines in zone.items() if lines}
        # A very long one would leave no room for the document itself.
        if _size(page[name]) > ANSWER_LIMIT // 8:
            page[name] = {"cut": "Too long to show here. Do not set it, since what it holds would be lost."}
    return {"page": page}


def _facts(item: WrittenItem) -> Json:
    """What stands where the text says `{name}`, as `facts`. The text itself keeps the name, which an edit sends
    back."""
    facts: dict[str, Json] = {}
    for name, known in item.field_info.items():
        if name in item.fields:
            facts[name] = {"value": item.fields[name]}
        elif known.get("missing"):
            label = known.get("label") or name
            said = {key: known[key] for key in ("type", "hint", "options") if known.get(key)}
            facts[name] = {"shows": f"[{label}]", "missing": True, "label": label, **said}
    # Very long ones would leave no room for the document itself.
    if _size(facts) > ANSWER_LIMIT // 4:
        for fact in facts.values():
            if len(str(value := fact.get("value", ""))) > FIRST_WORDS:
                fact.update(value=str(value)[:FIRST_WORDS], cut=True)
    if _size(facts) > ANSWER_LIMIT // 4:
        for fact in facts.values():
            fact.pop("hint", None)
            fact.pop("options", None)
    counted: Json = {}
    missing = [name for name, fact in facts.items() if fact.get("missing")]
    if _size(facts) > ANSWER_LIMIT // 4 and len(missing) > MISSING_NAMED:
        for name in missing[MISSING_NAMED:]:
            del facts[name]
        counted = {"missingFacts": len(missing)}
    return {"facts": cast(Json, facts), **counted} if facts else {}


def _theme(item: WrittenItem) -> Json:
    """The look, where one was set: what setTheme changes."""
    return {} if item.theme is None else {"theme": item.theme}


def _open_head(item: WrittenItem) -> Json:
    """All that is told of an item beside its pieces: where it stands, its running lines, facts and look, and what is
    left to fill with how to fill it."""
    head = {**_head(item), **_running(item), **_facts(item), **_theme(item)}
    if item.to_fill.get("count"):
        head |= {"toFill": _left(item.to_fill, item.pieces, item.field_info), "fill": HOW_TO_FILL}
    return head


def _opened(item: WrittenItem) -> Json:
    """The whole item when it fits an answer, else its outline."""
    head = _open_head(item)
    whole: Json = {"pieces": [*item.pieces], **({"sources": [*item.sources]} if item.sources else {})}
    if _size(whole) <= ANSWER_LIMIT - NOTES - _size(head):
        return {**head, **whole}
    return _outline(item, head=head)


def _elements(piece: Json) -> list[Json]:
    return cast(list[Json], piece.get("elements") or [])


def _every(pieces: list[Json]) -> Iterator[Json]:
    """Each piece, and each element of a slide, which has an id of its own."""
    for p in pieces:
        yield p
        yield from _elements(p)


def _said(piece: Json) -> Iterator[str]:
    """The text a person reads in a piece, in order."""
    if piece.get("kind") == "cover":
        yield from (x for part in ("label", "title", "subtitle") if isinstance(x := piece.get(part), str))
        for name in ("figures", "facts"):
            yield from (x for pair in cast("list[list[str]]", piece.get(name) or []) for x in pair)
        return
    for part in ("name", "text", "alt"):
        if isinstance(text := piece.get(part), str):
            yield text
    for part in ("items", "columns", "categories"):
        yield from (str(x) for x in cast("list[JsonValue]", piece.get(part) or []))
    for row in cast("list[list[JsonValue]]", piece.get("rows") or []):
        yield from (str(x) for x in row)
    yield from (str(x) for x in cast(Json, piece.get("cells") or {}).values())
    for element in _elements(piece):
        yield from _said(element)


def _entry(piece: Json) -> Json:
    """A piece as an outline lists it: `length` is the characters of its text, `starts` its first words."""
    said = [*_said(piece)]
    return {
        "id": piece["id"],
        "kind": piece["kind"],
        **{name: piece[name] for name in ("parent", "column") if name in piece},
        "length": sum(map(len, said)),
        "starts": " ".join(said)[:FIRST_WORDS],
    }


def _outline(item: WrittenItem, *, after: str | None = None, head: Json | None = None) -> Json:
    """An item as its writer needs it to go on: where it stands and its pieces, without their text, from the one after
    `after`. One that does not fit says how to ask for the rest."""
    head = head or _head(item)
    room = ANSWER_LIMIT - NOTES - _size(head) - len(GOES_ON)
    first = 0 if after is None else next(n for n, p in enumerate(item.pieces, 1) if p["id"] == after)
    listed: list[JsonValue] = []
    for piece in item.pieces[first:]:
        entry = _entry(piece)
        room -= _size(entry) + 2
        if room < 0 and listed:
            break
        listed.append(entry)
    out: Json = {**head, "outline": listed}
    if (last := first + len(listed)) < len(item.pieces):
        out["more"] = (
            f"The outline stops at piece {last} of {len(item.pieces)}. For the rest, call {VIEW} with after "
            f"{item.pieces[last - 1]['id']}."
        )
    return out


def _fitted(pieces: list[Json], room: int) -> Json:
    """The first of `pieces` that fit in `room`, and a note naming those that do not. A piece too long for an answer of
    its own is cut."""
    given: list[JsonValue] = []
    for n, piece in enumerate(pieces):
        size = _size(piece) + 2
        if size > room:
            left = [str(p["id"]) for p in pieces[n:]]
            if not given:
                given.append(_cut(piece, room))
                left = left[1:]
            if left:
                more = f"{len(left)} more did not fit. Read them with {VIEW}, naming them in pieces: "
                return {"pieces": given, "more": more + ", ".join(left[:10]) + (", ..." if len(left) > 10 else "")}
            break
        room -= size
        given.append(piece)
    return {"pieces": given}


def _cut(piece: Json, room: int) -> Json:
    """As much of a piece as fits in `room`, from its start, with a note that says it is not all of it."""
    room -= NOTES
    for part in LONG_PARTS:
        value = piece.get(part)
        if not isinstance(value, str | list | dict):
            continue

        def first(n: int, part: str = part, value: str | list[JsonValue] | Json = value) -> Json:
            kept: JsonValue = dict([*value.items()][:n]) if isinstance(value, dict) else value[:n]
            return {**piece, part: kept}

        low, high = 0, len(value)
        while low < high:
            middle = (low + high + 1) // 2
            low, high = (middle, high) if _size(first(middle)) <= room else (low, middle - 1)
        if _size(out := first(low)) <= room:
            note = (
                f"Cut: the first {low} of {len(value)} in {part}. Do not replace this piece from what is here, since "
                "the rest of it would be lost. Change it with replaceText or setCells."
            )
            return {**out, "cut": note}
    return {"id": piece["id"], "kind": piece["kind"], "cut": "This piece is too long to read here."}


async def _twice[T](send: Callable[[], Awaitable[T]]) -> T:
    """A write files-service answers the same when it is sent again, tried once more when its reply was lost."""
    try:
        return await send()
    except ServiceUnreachable:
        return await send()
