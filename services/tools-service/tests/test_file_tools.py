"""The built-in Files and Document types tools, by failure mode: another team's file or type read, an
install not serving or showing them, a name matching several files read at random, a long file flooding the model, a
large file's read still running when the tool answers, a second read paying again, documents-service's refusal
reaching the agent as a crash, a file the scan has not cleared, and a knowledge base's file read for a person who
may not read knowledge. files-service is ops_files_client's fake;
documents-service is faked on the routes the tools call, refusing a reused key with a different request as it does
(409)."""

from __future__ import annotations

import asyncio
import base64
import json
import re
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from ops_access.catalogue import Grant, encode_grid
from ops_documents_client import DocumentsClient
from ops_files_client import Purpose
from ops_files_client.testing import FakeFilesService
from ops_identity import ActingForPerson, ServiceClient, dev_service_signer
from ops_identity.acting_for import HeldAccess
from ops_tools.file_tools import MATCHES, TEXT_LIMIT, FileTools
from ops_tools.modules.seed import BUILT_IN
from ops_tools.registry import ToolRegistry
from ops_tools.tools import LocalToolRunner, ToolCaller

TENANT, OPS, RETAIL = "t_bank", "team_ops", "team_retail"
LEVY_ID = "dt_levy"
LEVY: dict[str, Any] = {"id": LEVY_ID, "name": "Levy notice", "fields": [{"key": "amount", "type": "number"}]}


def _team(request: httpx.Request) -> str:
    body = request.headers["Authorization"].removeprefix("Bearer ").split(".")[1]
    return str(json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["team_id"])


@dataclass
class FakeDocuments:
    """documents-service as the tools call it: types per team, a file's reading, a fields read, and a large file whose
    reading or read runs in the background for `polls` polls."""

    texts: dict[str, str] = field(default_factory=dict[str, str])
    # A file's pages after its text that could not be read, by number, each with the reason.
    unread: dict[str, dict[int, str]] = field(default_factory=dict[str, dict[int, str]])
    polls: int = 0
    refuse: tuple[int, str, str] | None = None
    asked: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    keys: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])
    reads: int = 0
    # The OCR mode each reading was asked with, and the readings made, by (file id, mode).
    ocr: list[str] = field(default_factory=list[str])
    readings: dict[tuple[str, str], int] = field(default_factory=dict[tuple[str, str], int])

    def _reading(self, file_id: str, status: str = "done") -> dict[str, Any]:
        text = self.texts.get(file_id, "")
        pages = [{"number": 1, "source": "text" if text else "none", "text": text}]
        for number, reason in self.unread.get(file_id, {}).items():
            pages.append({"number": number, "source": "none", "text": "", "unreadReason": reason})
        return {"fileId": file_id, "status": status, **({"pages": pages} if status == "done" else {})}

    def handle(self, request: httpx.Request) -> httpx.Response:
        team, path = _team(request), request.url.path
        if self.refuse:
            status, code, message = self.refuse
            return httpx.Response(status, json={"success": False, "error": {"code": code, "message": message}})
        if path == "/v1/document-types":
            listed = [LEVY] if team == OPS else []
            page = {
                "page": 1,
                "pageSize": 20,
                "total": len(listed),
                "totalPages": 1,
                "hasNext": False,
                "hasPrev": False,
            }
            return httpx.Response(200, json={"data": {"data": listed, "pagination": page, "facets": {}}})
        if path.startswith("/v1/document-types/"):
            if team == OPS and path.endswith(LEVY_ID):
                return httpx.Response(200, json={"data": LEVY})
            return httpx.Response(404, json={"success": False, "error": {"code": "not_found", "message": "no type"}})
        if path == "/v1/documents/readings":
            body = json.loads(request.content)
            asked = (str(body["fileId"]), str(body["ocr"]))
            self.ocr.append(asked[1])
            if asked not in self.readings:
                self.reads += 1
                self.readings[asked] = self.polls
            return httpx.Response(
                202 if self.readings[asked] else 200,
                json={"data": self._reading(asked[0], "reading" if self.readings[asked] else "done")},
            )
        if path.startswith("/v1/documents/readings/"):
            asked = (path.rsplit("/", 1)[-1], request.url.params["ocr"])
            self.readings[asked] = max(0, self.readings[asked] - 1)
            return httpx.Response(
                200, json={"data": self._reading(asked[0], "reading" if self.readings[asked] else "done")}
            )
        if path == "/v1/documents/extractions":
            body = json.loads(request.content)
            key = request.headers["Idempotency-Key"]
            if key in self.keys and self.keys[key] != body:
                conflict = {"code": "idempotency_conflict", "message": "the key was used for another request"}
                return httpx.Response(409, json={"success": False, "error": conflict})
            if key in self.keys and not self.polls:
                return httpx.Response(200, json={"data": self._done(body)})
            self.keys[key] = body
            self.reads += 1
            self.asked.append(body)
            if self.polls:
                return httpx.Response(202, json={"data": {"id": "ext_1", "status": "running"}})
            return httpx.Response(200, json={"data": self._done(body)})
        if path == "/v1/documents/extractions/ext_1":
            self.polls -= 1
            status = "running" if self.polls > 0 else "done"
            answer = {"id": "ext_1", "status": status, **(self._done(self.asked[-1]) if status == "done" else {})}
            return httpx.Response(200, json={"data": answer})
        return httpx.Response(404, json={"success": False, "error": {"code": "no_route", "message": path}})

    def _done(self, body: dict[str, Any]) -> dict[str, Any]:
        fields = {"amount": {"value": 1500, "confidence": 0.96, "needsReview": False}}
        return {"id": "ext_1", "status": "done", "outcome": "ok", "fields": fields, "documentType": {"id": LEVY_ID}}

    def client(self) -> DocumentsClient:
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.handle), base_url="http://documents")
        return DocumentsClient(
            ServiceClient(http, dev_service_signer(), "tools", "documents", ["documents:view", "documents:run"])
        )


async def _upload(
    files: FakeFilesService, team: str, name: str, text: str = "x", *, scan: str = "clean",
    purpose: Purpose = "case_attachment",
) -> str:  # fmt: skip
    client = files.client(service="kb", scopes=["files:view", "files:create", "files:edit"])
    stored = await client.write(
        TENANT, team, text.encode(), name=name, mime="text/plain", purpose=purpose, uploaded_by="maya"
    )
    files.files[stored.file.id]["scan"] = {"status": scan}
    return stored.file.id


async def _rig(texts: dict[str, str] | None = None, **docs: Any) -> tuple[FileTools, FakeFilesService, FakeDocuments]:
    files, documents = FakeFilesService(), FakeDocuments(texts=texts or {}, **docs)
    tools = FileTools(files.client(service="tools", scopes=["files:view"]), documents.client(), sleep=_no_wait)
    return tools, files, documents


async def _no_wait(_s: float) -> None:
    return None


async def _call(tools: FileTools, tool: str, team: str = OPS, **arguments: Any) -> Any:
    return await tools.run(tool, arguments, tenant=TENANT, team=team)


async def test_a_file_is_read_by_name_and_its_fields_by_type() -> None:
    tools, files, documents = await _rig()
    fid = await _upload(files, OPS, "levy-notice.txt")
    documents.texts[fid] = "Levy of 1,500.00 on account CHQ-2219"
    text = await _call(tools, "read_file", file="levy-notice.txt")
    assert text.ok and text.output["text"].startswith("Levy of 1,500.00"), text.output
    assert documents.ocr == ["auto"], "a scan is read only with OCR on"
    fields = await _call(tools, "read_document", file=fid, documentType="Levy notice")
    assert fields.ok and fields.output["fields"]["amount"]["value"] == 1500, fields.output
    assert documents.asked[-1]["documentTypeId"] == "dt_levy"
    # The same reads again, in a later turn, are the reads already made: nothing is read or paid for twice.
    reads = documents.reads
    assert (await _call(tools, "read_file", file=fid)).ok and (
        await _call(tools, "read_document", file=fid, documentType="dt_levy")
    ).ok
    assert documents.reads == reads


async def test_a_file_the_scan_has_not_cleared_is_not_read() -> None:
    tools, files, documents = await _rig()
    fid = await _upload(files, OPS, "new.txt", scan="pending")
    read = await _call(tools, "read_file", file=fid)
    assert not read.ok and "virus scan" in read.output["error"] and documents.reads == 0


async def test_another_teams_file_is_not_found() -> None:
    tools, files, _ = await _rig()
    fid = await _upload(files, RETAIL, "levy-notice.txt")
    by_name = await _call(tools, "read_file", file="levy-notice.txt")
    by_id = await _call(tools, "read_file", file=fid)
    type_elsewhere = await _call(tools, "read_document", team=RETAIL, file=fid, documentType="dt_levy")
    assert not by_name.ok and "no file named" in by_name.output["error"]
    assert not by_id.ok and not type_elsewhere.ok and "no document type" in type_elsewhere.output["error"]


async def test_an_ambiguous_name_lists_the_matches() -> None:
    tools, files, _ = await _rig()
    await _upload(files, OPS, "levy-notice-march.txt", "a")
    await _upload(files, OPS, "levy-notice-april.txt", "b")
    found = await _call(tools, "read_file", file="levy-notice")
    assert not found.ok and len(found.output["files"]) == 2, found.output


async def test_text_is_cut_with_a_note() -> None:
    tools, files, documents = await _rig()
    fid = await _upload(files, OPS, "contract.txt")
    documents.texts[fid] = "w" * (TEXT_LIMIT + 10)
    read = await _call(tools, "read_file", file=fid)
    assert read.ok and len(read.output["text"]) == TEXT_LIMIT and "Cut at" in read.output["note"]


async def test_a_large_files_read_is_waited_for() -> None:
    tools, files, documents = await _rig(polls=3)
    fid = await _upload(files, OPS, "big.txt")
    documents.texts[fid] = "the whole book"
    read = await _call(tools, "read_file", file=fid)
    assert read.ok and read.output["text"] == "the whole book", read.output


async def test_a_refusal_is_a_tool_error(monkeypatch: Any) -> None:
    tools, files, _ = await _rig(refuse=(422, "unreadable", "the file has no text layer"))
    fid = await _upload(files, OPS, "scan.txt")
    read = await _call(tools, "read_file", file=fid)
    assert not read.ok and "no text layer" in read.output["error"], read.output
    # files-service failing while a name's match is looked at for the person: no answer about the file, so no text.
    real = FakeFilesService.handle
    asked: list[str] = []

    def down_for_a_match(self: FakeFilesService, request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and re.fullmatch(r"/v1/files/fil_\d+", request.url.path):
            asked.append(request.url.path)
            return httpx.Response(503, json={"success": False, "error": {"code": "unavailable", "message": "down"}})
        return real(self, request)

    # Before the rig: a client holds the handler it was made with.
    monkeypatch.setattr(FakeFilesService, "handle", down_for_a_match)
    tools, files, documents = await _rig()
    await _knowledge_file(files, documents, "staff-rates.txt")
    named = await _ask(tools, "read_file", _person(KNOWLEDGE), file="staff-rates.txt")
    assert asked, "the match's own detail was never asked for"
    assert not named.ok and RATES not in json.dumps(named.output) and documents.reads == 0, named.output


async def test_every_install_serves_them_and_shows_their_cards(local_catalog: Any, store: Any, tenant: str) -> None:
    registry = ToolRegistry(local_catalog, store)
    resolved = [await registry.resolve(t, tenant_id=tenant) for t in ("read_file", "read_document")]
    assert all(r is not None and r.access == "read" for r in resolved), resolved
    assert {"read_file", "read_document"} <= {t["name"] for t in await registry.grantable(tenant)}
    assert {"files", "document-types"} <= {str(a["id"]) for a in BUILT_IN}


async def test_a_file_named_by_the_model_reaches_only_the_one_file_route(monkeypatch: Any) -> None:
    asked: list[bytes] = []
    real = FakeFilesService.handle

    def seen(self: FakeFilesService, request: httpx.Request) -> httpx.Response:
        asked.append(request.url.raw_path)
        return real(self, request)

    monkeypatch.setattr(FakeFilesService, "handle", seen)
    tools, files, documents = await _rig()
    # A file's text can steer the model's arguments: these would climb out of /v1/files/{id} to another route.
    for ref in ("../scan-results", "..", "x/content", "x?purpose=chat_attachment"):
        out = await _call(tools, "read_file", file=ref)
        assert not out.ok, out.output
    by_id = [p for p in asked if not p.startswith(b"/v1/files?")]
    assert by_id == [b"/v1/files/x%3Fpurpose%3Dchat_attachment"], by_id
    assert documents.reads == 0
    fid = await _upload(files, OPS, "levy-notice.txt")
    typed = await _call(tools, "read_document", file=fid, documentType="levy/../notice")
    assert not typed.ok and "no document type" in typed.output["error"], typed.output


RATES = "Staff mortgage rates: 3.1% fixed for five years"
# What Lena holds beside knowledge: she works cases and may read the team's ordinary files.
CASES: list[Grant] = [("cases", "view", "all")]
KNOWLEDGE: list[Grant] = [*CASES, ("knowledge", "view", "all")]


def _person(cells: list[Grant]) -> ActingForPerson:
    access: HeldAccess = {"roles": {OPS: "clerk"}, "access": {OPS: ["clerk"]}, "grids": {"clerk": encode_grid(cells)}}
    return ActingForPerson(sub="usr_lena", email="lena@bank.test", name="Lena", team_id=OPS, access=access)


async def _ask(tools: FileTools, tool: str, who: ActingForPerson | None, **arguments: Any) -> Any:
    """The tool as the gateway runs it for an agent's call in team_ops, acting for `who` (nobody for a schedule)."""
    caller = ToolCaller(tenant_id=TENANT, team_id=OPS, sub="service:agents", kind="service", acting_for=who)
    runner = LocalToolRunner([], file_tools=tools)  # pyright: ignore[reportArgumentType]
    return await runner.run(tool, arguments, key="k1", caller=caller)


async def _knowledge_file(files: FakeFilesService, documents: FakeDocuments, name: str) -> str:
    fid = await _upload(files, OPS, name, name, purpose="knowledge_source")
    documents.texts[fid] = RATES
    return fid


async def test_a_knowledge_file_named_by_id_is_read_only_for_a_person_who_may_read_knowledge() -> None:
    tools, files, documents = await _rig()
    fid = await _knowledge_file(files, documents, "staff-rates.txt")
    read = await _ask(tools, "read_file", _person(CASES), file=fid)
    assert (read.ok, "text" in read.output, documents.reads) == (False, False, 0), read.output


async def test_a_knowledge_file_named_by_name_is_read_only_for_a_person_who_may_read_knowledge() -> None:
    tools, files, documents = await _rig()
    await _knowledge_file(files, documents, "staff-rates.txt")
    read = await _ask(tools, "read_file", _person(CASES), file="staff-rates.txt")
    assert (read.ok, "text" in read.output, documents.reads) == (False, False, 0), read.output


async def test_a_name_matching_several_files_lists_only_those_the_person_may_read() -> None:
    tools, files, documents = await _rig()
    await _knowledge_file(files, documents, "rates-staff.txt")
    await _knowledge_file(files, documents, "rates-board.txt")
    await _upload(files, OPS, "rates-letter-march.txt", "a")
    await _upload(files, OPS, "rates-letter-april.txt", "b")
    found = await _ask(tools, "read_file", _person(CASES), file="rates")
    listed = sorted(f["name"] for f in found.output.get("files", []))
    assert not found.ok and listed == ["rates-letter-april.txt", "rates-letter-march.txt"], found.output
    assert "rates-staff" not in json.dumps(found.output) and "rates-board" not in json.dumps(found.output)


async def test_a_knowledge_files_fields_are_read_only_for_a_person_who_may_read_knowledge() -> None:
    tools, files, documents = await _rig()
    fid = await _knowledge_file(files, documents, "staff-rates.txt")
    fields = await _ask(tools, "read_document", _person(CASES), file=fid, documentType="Levy notice")
    assert (fields.ok, "fields" in fields.output, documents.asked) == (False, False, []), fields.output


async def test_a_file_a_knowledge_source_uses_is_a_knowledge_file_whatever_its_purpose() -> None:
    tools, files, documents = await _rig()
    fid = await _upload(files, OPS, "rates-memo.txt", "memo")
    documents.texts[fid] = RATES
    # A source of a knowledge base uses the file; the list a name search reads says nothing of it, the file's own
    # detail does.
    await files.client().attach(TENANT, OPS, fid, type="source", ref_id="src_rates", name="Rates")
    read = await _ask(tools, "read_file", _person(CASES), file="rates-memo.txt")
    assert (read.ok, "text" in read.output, documents.reads) == (False, False, 0), read.output


async def test_a_person_with_knowledge_an_ordinary_file_and_a_call_with_nobody_behind_it_are_still_read() -> None:
    tools, files, documents = await _rig()
    rates = await _knowledge_file(files, documents, "staff-rates.txt")
    letter = await _upload(files, OPS, "levy-notice.txt", "levy")
    documents.texts[letter] = "Levy of 1,500.00 on account CHQ-2219"
    may = await _ask(tools, "read_file", _person(KNOWLEDGE), file=rates)
    ordinary = await _ask(tools, "read_file", _person(CASES), file="levy-notice.txt")
    scheduled = await _ask(tools, "read_file", None, file=letter)
    assert may.ok and may.output["text"] == RATES, may.output
    assert ordinary.ok and ordinary.output["text"].startswith("Levy of"), ordinary.output
    assert scheduled.ok and scheduled.output["text"].startswith("Levy of"), scheduled.output
    # A schedule has nobody behind it: the team acts, and it reads its knowledge base's file.
    as_team = await _ask(tools, "read_file", None, file=rates)
    assert as_team.ok and as_team.output["text"] == RATES, as_team.output


SEARCH_DOWN = "The team's files cannot be searched right now. Try again in a moment."
# What files-service says of itself when a match's lookup fails; none of it is for the person asking.
INSIDE = "upstream connect error 10.0.0.7"


async def _named_while_lookups_fail(monkeypatch: Any, failing: int) -> Any:
    """read_file by a name two of the team's files match, while the lookup of `failing` of the matches fails. The
    failing lookups answer together, once each has been asked, so two fail at once and not one after the other."""
    real = FakeFilesService.handle
    down: set[str] = set()
    asked: list[str] = []
    all_asked = asyncio.Event()

    async def refused() -> httpx.Response:
        await asyncio.wait_for(all_asked.wait(), timeout=5)
        return httpx.Response(503, json={"success": False, "error": {"code": "unavailable", "message": INSIDE}})

    def down_for_some(self: FakeFilesService, request: httpx.Request) -> Any:
        if request.method == "GET" and request.url.path in down:
            asked.append(request.url.path)
            if len(asked) == failing:
                all_asked.set()
            return refused()
        return real(self, request)

    # Before the rig: a client holds the handler it was made with.
    monkeypatch.setattr(FakeFilesService, "handle", down_for_some)
    tools, files, _ = await _rig()
    # Different text: the same bytes in one team are one file.
    ids = [await _upload(files, OPS, name, name) for name in ("report-march.txt", "report-april.txt")]
    assert len(set(ids)) == 2, ids
    down.update(f"/v1/files/{fid}" for fid in ids[:failing])
    named = await _ask(tools, "read_file", _person(CASES), file="report")
    assert len(asked) == failing, "the search itself worked; only the matches' lookups were to fail"
    return named


async def test_a_match_that_cannot_be_looked_up_is_answered_in_one_plain_sentence(monkeypatch: Any) -> None:
    """The name's search works and one match's lookup fails: the person is told to try again, in fixed words."""
    named = await _named_while_lookups_fail(monkeypatch, failing=1)
    assert not named.ok and named.output["error"] == SEARCH_DOWN, named.output
    assert INSIDE not in json.dumps(named.output) and "10.0.0.7" not in json.dumps(named.output), named.output


async def test_two_matches_that_cannot_be_looked_up_are_answered_in_the_same_sentence(monkeypatch: Any) -> None:
    """Two lookups failing at once still give the one fixed sentence, never the failures themselves."""
    named = await _named_while_lookups_fail(monkeypatch, failing=2)
    assert not named.ok and named.output["error"] == SEARCH_DOWN, named.output
    assert INSIDE not in json.dumps(named.output) and "10.0.0.7" not in json.dumps(named.output), named.output


REACH_DOWN = "The team's files cannot be reached right now. Try again in a moment."


async def test_a_file_named_by_id_that_cannot_be_looked_up_is_answered_in_one_plain_sentence(monkeypatch: Any) -> None:
    """The file's own lookup fails: the person is told to try again, in fixed words, and nothing is read."""
    real = FakeFilesService.handle
    down: set[str] = set()
    asked: list[str] = []

    def down_for_the_file(self: FakeFilesService, request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path in down:
            asked.append(request.url.path)
            return httpx.Response(503, json={"success": False, "error": {"code": "unavailable", "message": INSIDE}})
        return real(self, request)

    # Before the rig: a client holds the handler it was made with.
    monkeypatch.setattr(FakeFilesService, "handle", down_for_the_file)
    tools, files, documents = await _rig()
    fid = await _upload(files, OPS, "report-march.txt")
    down.add(f"/v1/files/{fid}")
    read = await _ask(tools, "read_file", _person(CASES), file=fid)
    assert asked == [f"/v1/files/{fid}"], "the file's own lookup was the one call to fail"
    assert not read.ok and read.output["error"] == REACH_DOWN, read.output
    assert INSIDE not in json.dumps(read.output) and "10.0.0.7" not in json.dumps(read.output), read.output
    assert documents.reads == 0


def _newest_first(monkeypatch: Any) -> list[list[str]]:
    """The fake's name search answering as files-service does: newest first, and no more rows than the page asked
    for. Returns the names each search left out, for a test to see that an older file lay past the page."""
    real = FakeFilesService.handle
    left_out: list[list[str]] = []

    def paged(self: FakeFilesService, request: httpx.Request) -> httpx.Response:
        answer = real(self, request)
        if request.method == "GET" and request.url.path == "/v1/files" and answer.status_code == 200:
            size = int(request.url.params["pageSize"])
            rows = list(reversed(answer.json()["data"]["data"]))
            left_out.append([str(r["name"]) for r in rows[size:]])
            return httpx.Response(200, json={"data": {"data": rows[:size], "pagination": {"total": len(rows)}}})
        return answer

    # Before a rig is made: a client holds the handler it was made with.
    monkeypatch.setattr(FakeFilesService, "handle", paged)
    return left_out


async def test_a_name_nobody_has_and_a_name_only_knowledge_files_have_get_one_reply_that_says_why(
    monkeypatch: Any,
) -> None:
    """Asked for by name, a file that does not exist, one the person may not read and one older than the newest
    files of that name are answered alike, whole: one sentence giving each reason, with no count, no id and no name
    but the one typed."""
    left_out = _newest_first(monkeypatch)
    typed = "salaries.xlsx"
    tools, _, _ = await _rig()
    nobody_has = await _ask(tools, "read_file", _person(CASES), file=typed)
    tools, files, documents = await _rig()
    fid = await _knowledge_file(files, documents, "Salaries.xlsx")
    held_back = await _ask(tools, "read_file", _person(CASES), file=typed)
    # The file is there, and named by its id it is answered as before.
    by_id = await _ask(tools, "read_file", _person(CASES), file=fid)
    assert (by_id.ok, by_id.output) == (
        False,
        {
            "error": "This file belongs to a knowledge base, and the person asking may not read knowledge.",
            "code": "role_required",
        },
    ), by_id.output
    assert documents.reads == 0
    # An older file the person may read, then as many newer knowledge files of that name as a search reads.
    tools, files, documents = await _rig()
    older = await _upload(files, OPS, "old-Salaries.xlsx", "last year")
    newer = [await _knowledge_file(files, documents, f"{n}-Salaries.xlsx") for n in range(MATCHES)]
    assert len({older, *newer}) == MATCHES + 1
    left_out.clear()
    older_lies_past = await _ask(tools, "read_file", _person(CASES), file=typed)
    assert left_out == [["old-Salaries.xlsx"]], "the search was to read the newest files only, past which the older lay"
    assert documents.reads == 0
    for same in (held_back, older_lies_past):
        assert (same.ok, same.output) == (nobody_has.ok, nobody_has.output), (same, nobody_has)
    said = json.dumps([held_back.output, older_lies_past.output])
    assert "Salaries.xlsx" not in said, said
    assert not any(file_id in said for file_id in (fid, older, *newer)), said
    assert (nobody_has.ok, nobody_has.output) == (
        False,
        {
            "error": f"No file named {typed} that the person asking may open is among the newest files of that name, "
            "because none has that name, or it belongs to a knowledge base and the person asking may not read "
            "knowledge, or it is an older file, so give the file's id."
        },
    ), nobody_has.output


async def test_a_name_search_that_stopped_at_its_limit_says_more_files_may_match(monkeypatch: Any) -> None:
    """Failure mode: the search returned as many files as its limit, so more may match, and the reply lists them as
    if they were all. Failure mode: a search that returned fewer than its limit says more may match."""
    left_out = _newest_first(monkeypatch)
    for count, past_the_page in ((MATCHES, 0), (MATCHES + 2, 2)):
        tools, files, _ = await _rig()
        # Different text: the same bytes in one team are one file.
        ids = {await _upload(files, OPS, f"levy-notice-{n}.txt", str(n)) for n in range(count)}
        assert len(ids) == count, ids
        left_out.clear()
        at_limit = await _call(tools, "read_file", file="levy-notice")
        assert [len(names) for names in left_out] == [past_the_page], left_out
        assert not at_limit.ok and len(at_limit.output["files"]) == MATCHES, at_limit.output
        assert at_limit.output.get("more") is True, at_limit.output
    tools, files, _ = await _rig()
    await _upload(files, OPS, "levy-notice-march.txt", "a")
    await _upload(files, OPS, "levy-notice-april.txt", "b")
    under = await _call(tools, "read_file", file="levy-notice")
    assert not under.ok and len(under.output["files"]) == 2, under.output
    assert "more" not in under.output, under.output


async def _several_for_a_person(held_back: int) -> dict[str, Any]:
    """The reply to a person who may not read knowledge, for a name two files they may read match, beside
    `held_back` knowledge files of that name; each listed file is told by its name, since ids differ by rig."""
    tools, files, documents = await _rig()
    for name in ("levy-notice-march.txt", "levy-notice-april.txt"):
        await _upload(files, OPS, name, name)
    for n in range(held_back):
        await _knowledge_file(files, documents, f"levy-notice-staff-{n}.txt")
    reply = await _ask(tools, "read_file", _person(CASES), file="levy-notice")
    assert not reply.ok, reply.output
    return {**reply.output, "files": sorted(f["name"] for f in reply.output["files"])}


@pytest.mark.parametrize("held_back", [1, MATCHES - 2])
async def test_a_reply_to_a_person_is_the_same_with_and_without_files_held_back_from_them(held_back: int) -> None:
    """Failure mode: knowledge files of that name, held back from the person, change the reply (it says more files
    may match only when they fill the search), so the reply tells them such files exist."""
    alone, beside = await _several_for_a_person(0), await _several_for_a_person(held_back)
    assert alone["files"] == ["levy-notice-april.txt", "levy-notice-march.txt"], alone
    assert beside == alone, (beside, alone)


async def test_a_reply_to_a_person_always_says_more_files_may_match() -> None:
    """Failure mode: with a person behind the call, the reply says more files may match only when the search
    returned as many as its limit, which files held back from them can cause."""
    for held_back in (0, 1, MATCHES - 2):
        reply = await _several_for_a_person(held_back)
        assert reply.get("more") is True, (held_back, reply)


# A paper of 60,000 characters whose last page alone holds the answer.
ANSWER = "The parties settle at 4,317.20."
PAPER = ("word " * 12_000)[: 60_000 - len(ANSWER)] + ANSWER


async def _paper() -> tuple[FileTools, FakeDocuments, str]:
    tools, files, documents = await _rig()
    fid = await _upload(files, OPS, "paper.pdf")
    documents.texts[fid] = PAPER
    return tools, documents, fid


async def test_a_fact_on_the_last_page_is_found_by_reading_on_from_where_each_answer_stopped() -> None:
    tools, documents, fid = await _paper()
    first = await _call(tools, "read_file", file=fid)
    assert first.ok and first.output["text"] == PAPER[:TEXT_LIMIT], first.output
    text, end, left = first.output["text"], first.output.get("end"), first.output.get("left")
    assert (end, left) == (TEXT_LIMIT, len(PAPER) - TEXT_LIMIT), "the first answer says where to go on"
    while left:
        read = await _call(tools, "read_file", file=fid, start=end)
        assert read.ok and read.output.get("start") == end, {**read.output, "text": "…"}
        text, end, left = text + read.output["text"], read.output["end"], read.output["left"]
        assert left == len(PAPER) - end
    assert text == PAPER and ANSWER in text
    assert documents.reads == 1, "every part comes from the one reading already made"


async def test_pages_that_could_not_be_read_are_named_in_every_answer_of_their_file() -> None:
    tools, documents, fid = await _paper()
    documents.unread[fid] = {4: "no text found, even by OCR", 7: "reading the page took over 60 seconds"}
    first = await _call(tools, "read_file", file=fid)
    last = await _call(tools, "read_file", file=fid, start=first.output["end"])
    assert [r.output.get("unread") for r in (first, last)] == ["Pages 4 and 7 could not be read."] * 2, last.output


@pytest.mark.parametrize("start", [-1, len(PAPER), len(PAPER) + TEXT_LIMIT, True, "20000"])
async def test_a_start_point_outside_the_file_is_refused_with_the_places_it_has(start: Any) -> None:
    tools, _, fid = await _paper()
    read = await _call(tools, "read_file", file=fid, start=start)
    assert not read.ok and "text" not in read.output, {k: str(v)[:80] for k, v in read.output.items()}
    assert read.output["error"] == "start is a whole number from 0 to 59999 in this file."


async def test_a_start_point_is_no_way_into_a_file_the_caller_may_not_read() -> None:
    tools, files, documents = await _rig()
    fid = await _knowledge_file(files, documents, "staff-rates.txt")
    allowed = await _ask(tools, "read_file", _person(KNOWLEDGE), file=fid, start=6)
    assert allowed.ok and allowed.output["text"] == RATES[6:], allowed.output
    refused = await _ask(tools, "read_file", _person(CASES), file=fid, start=6)
    assert not refused.ok and refused.output["code"] == "role_required" and "left" not in refused.output, refused
    elsewhere = await _call(tools, "read_file", team=RETAIL, file=fid, start=6)
    assert not elsewhere.ok and "text" not in elsewhere.output, elsewhere.output
