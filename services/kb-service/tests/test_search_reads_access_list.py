"""Search and the access list a source gives each document, by failure mode: a person the list does not name finds the
document by keyword, by meaning or by both; the Playground and the written answer quote it to them; the list ranks
beside the others, so the open documents lose their places to restricted ones before the filter runs; a source that
lists nobody leaves the document to everybody; and a permission change at the source that arrives with unchanged text
never lands.

Two people on one team sign in as viewers (no role that could see past a list), and a third, a builder, syncs the
source. A list names a person by email or by sign-in id (`usr_` and the name before the @, as `_person` signs them
in); a document with no list is visible to every reader of the base."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_kb.agents import StaticAgents
from ops_kb.app import create_kb_app
from ops_kb.files import KnowledgeFiles
from ops_kb.query_steps import ModelsQuery
from ops_kb.store.vectors import PgVectorStore
from ops_kb.tool_sources import Answer
from ops_policy import mint
from ops_service_kit.model_calls import ModelCalls
from ops_service_kit.settings import Settings
from ops_store import isolation

from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_ownership import PLATFORM, _jwks, _no_keys  # pyright: ignore[reportPrivateUsage]
from .test_query_answer import FACT, ScriptedChat
from .test_readings import documents
from .vectors_fake import ConceptEmbedder

TEAM = "team_lending"
JAMES, ANA, BEN, CARL = (f"{n}@harborpine.example" for n in ("james", "ana", "ben", "carl"))
ANA_ID = "usr_ana"
LIST, GET = "library_list_pages", "library_get_page"
KEYWORD = {"searchMode": "keyword", "rerank": False}

REPAY = "You can repay all or part of your loan at any time; an early repayment charge may apply."
QUESTION = "early repayment charge on my loan"
LANES = {"keyword": ["keyword"], "meaning": ["meaning"], "hybrid": ["keyword", "meaning"]}


def page(title: str, note: str) -> str:
    """A page's HTML. Each page's text differs, or the duplicate rule leaves all but one out of search."""
    return f"<h1>{title}</h1><p>{REPAY} {note}</p>"


class Library:
    """A document library as a connection's plugin: pages, each with the people the library lets read it (`None` when
    it says nothing). `put` moves the page's modified time, which is what makes the next sync fetch it again."""

    def __init__(self) -> None:
        self.pages: dict[str, dict[str, Any]] = {}
        self.tick = 0
        # The library's permission call failing (a 4xx or 5xx): each page comes back with its text and no list at all.
        self.permissions_fail = False

    def put(self, key: str, title: str, body: str, allowed: list[str] | None = None) -> None:
        self.tick += 1
        self.pages[key] = {"title": title, "body": body, "allowed": allowed, "at": self._stamp(self.tick)}

    @staticmethod
    def _stamp(tick: int) -> str:
        return f"2026-11-01T{tick // 3600:02d}:{tick // 60 % 60:02d}:{tick % 60:02d}Z"

    async def source_hosts(self, tenant_id: str, team_id: str, cfg: dict[str, Any], **_: Any) -> list[dict[str, Any]]:
        return []

    async def declared(self, tenant_id: str, team_id: str) -> list[dict[str, Any]]:
        return [
            {
                "plugin": "opsai.library", "source": "pages", "title": "Library pages", "listTool": LIST,
                "getTool": GET, "deletedTool": None, "schedule": {"kind": "daily", "time": "02:00"},
                "connectionId": "con_library", "signIn": "team", "connectionStatus": "healthy",
            }
        ]  # fmt: skip

    async def call(self, tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        if tool == LIST:
            rows = sorted(self.pages.items(), key=lambda kv: kv[1]["at"])
            if args.get("since"):
                rows = [kv for kv in rows if kv[1]["at"] > args["since"]]
            out: dict[str, Any] = {"items": [{"id": k, "title": v["title"], "updated_at": v["at"]} for k, v in rows]}
            if rows:
                out["watermark"] = rows[-1][1]["at"]
            return Answer(True, out)
        found = self.pages[str(args["id"])]
        item: dict[str, Any] = {
            "id": args["id"], "title": found["title"], "mime": "text/html", "content": found["body"],
            "url": f"https://library.test/{args['id']}",
        }  # fmt: skip
        if found["allowed"] is not None and not self.permissions_fail:
            item["allowed"] = found["allowed"]
        return Answer(True, item)


class BusyReadings(LocalReadings):
    """documents-service with a full queue: the first ask for each file is answered `reading`, and the file is read
    once an event (or the schedule) comes for it, as in test_readings."""

    async def reading(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        self.pending.setdefault(file_id, 1)
        return await super().reading(tenant, team, file_id, ocr=ocr, pictures=pictures)


class Base:
    def __init__(self, kb_id: str, source_id: str) -> None:
        self.kb_id, self.source_id = kb_id, source_id


class Stack:
    """kb-service with the library behind it, and people who sign in to it. Each person is its own app on the same
    tenant, with a token as platform-service issues it: a name, a team and a role in it."""

    def __init__(
        self, engine: AsyncEngine, tenant: str, files: KnowledgeFiles, embedder: ConceptEmbedder | None
    ) -> None:
        self.engine, self.tenant, self.files, self.embedder = engine, tenant, files, embedder
        self.library = Library()
        # One documents-service for every person's app, so a reading a sync waits on is the one an event settles.
        self.readings: LocalReadings = LocalReadings(files)
        self.chat = ScriptedChat(says="Wire fees are in the fee schedule.")
        self.models = httpx.AsyncClient(transport=httpx.MockTransport(self.chat.answer), base_url="http://models")
        self.people: dict[str, httpx.AsyncClient] = {}

    def _person(self, email: str, role: str) -> httpx.AsyncClient:
        # The service tokens documents-service sends its events with are checked as in the dev app.
        services = ServiceAuth(
            audience="kb", verifiers=service_verifiers(Settings(), "kb"), scopes=Settings().service_scopes
        )
        auth = Auth(
            Identity(audience="kb", jwks=_jwks, introspect=_no_keys, key_cache_s=0, services=services), services
        )
        app = create_kb_app(
            self.engine, auth=auth, files=self.files, agents=StaticAgents(),
            tools=self.library,  # type: ignore[arg-type]
            readings=self.readings, embedder=self.embedder, schedule=False,
            query_model=ModelsQuery(ModelCalls(self.models, "kb-key")),
        )  # fmt: skip
        claims = {
            "sub": f"usr_{email.split('@', maxsplit=1)[0]}", "email": email, "name": email, "kind": "person",
            "security_team": "team_security", "aud": ["kb"], "tenant_id": self.tenant, "team_ids": [TEAM],
            "roles": {TEAM: role}, "auth_method": "session",
        }  # fmt: skip
        headers = {"Authorization": f"Bearer {mint(claims, PLATFORM, ttl_s=TEST_TOKEN_TTL_S)}", "X-Team-Id": TEAM}
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://kb", headers=headers)

    def as_(self, email: str) -> httpx.AsyncClient:
        """The person's client: James builds, everyone else only reads."""
        if email not in self.people:
            self.people[email] = self._person(email, "builder" if email == JAMES else "viewer")
        return self.people[email]

    async def close(self) -> None:
        for c in [*self.people.values(), self.models]:
            await c.aclose()

    async def sync(self, source_id: str) -> dict[str, Any]:
        run = data(await self.as_(JAMES).post(f"/v1/sources/{source_id}/sync", json={"full": False}))
        assert run["status"] == "success", run
        return run

    async def base(self, retrieval: dict[str, Any]) -> Base:
        """One base over the library's pages as they are, synced."""
        james = self.as_(JAMES)
        config = {"plugin": "opsai.library", "source": "pages"}
        src = data(await james.post("/v1/sources", json={"type": "tool", "name": "Library", "config": config}), 201)
        body = {"name": "Lending library", "owner": JAMES, "sourceIds": [src["id"]], "retrieval": retrieval}
        kb = data(await james.post("/v1/knowledge-bases", json=body), 201)
        await self.sync(src["id"])
        return Base(kb["id"], src["id"])

    async def search(self, email: str, base: Base, question: str = QUESTION, **extra: Any) -> dict[str, Any]:
        body = {"kbIds": [base.kb_id], "question": question, **extra}
        return data(await self.as_(email).post("/v1/knowledge-bases/search", json=body))

    async def titles(self, email: str, base: Base, question: str = QUESTION, **extra: Any) -> set[str]:
        return {p["title"] for p in (await self.search(email, base, question, **extra))["passages"]}


@pytest.fixture
async def stack(engine: AsyncEngine, tenant: str, tmp_path: Path) -> AsyncIterator[Stack]:
    s = Stack(engine, tenant, KnowledgeFiles(tmp_path), None)
    yield s
    await s.close()


@pytest.fixture
async def vector_stack(engine: AsyncEngine, tenant: str, tmp_path: Path) -> AsyncIterator[Stack]:
    with isolation.tenant_wide("test: whether the database has pgvector", tenant_id=tenant):
        has_vectors = await PgVectorStore(engine).ready()
    if not has_vectors:
        pytest.skip("This PostgreSQL has no pgvector; make db-move-image moves the local stack onto it.")
    s = Stack(engine, tenant, KnowledgeFiles(tmp_path), ConceptEmbedder())
    yield s
    await s.close()


@pytest.mark.parametrize("mode", ["keyword", "meaning", "hybrid"])
async def test_a_person_the_list_does_not_name_never_finds_the_document(vector_stack: Stack, mode: str) -> None:
    lib = vector_stack.library
    lib.put("waiver", "Rate waiver memo", page("Rate waiver memo", "Waivers need a second signature."), [ANA])
    lib.put("playbook", "Collections playbook", page("Collections playbook", "Call within two days."), [ANA_ID])
    lib.put("board", "Board pack", page("Board pack", "Quarterly figures for directors."), [CARL])
    lib.put("notes", "Escalation notes", page("Escalation notes", "Hand to the duty manager."), [BEN])
    lib.put("handbook", "Branch handbook", page("Branch handbook", "Opening hours are posted at each branch."))
    base = await vector_stack.base({"searchMode": mode, "rerank": False})
    # Ana first: a fixture that finds nothing at all fails here, not as a pass for Ben.
    ana = await vector_stack.search(ANA, base)
    assert {p["title"] for p in ana["passages"]} == {"Rate waiver memo", "Collections playbook", "Branch handbook"}, ana
    ben = await vector_stack.search(BEN, base)
    assert ben["lanes"]["ran"] == LANES[mode], ben["lanes"]
    assert {p["title"] for p in ben["passages"]} == {"Escalation notes", "Branch handbook"}, ben["passages"]


@pytest.mark.parametrize("route", ["query", "answers"])
async def test_the_playground_and_the_written_answer_never_quote_a_document_the_list_does_not_name(
    stack: Stack, route: str
) -> None:
    lib = stack.library
    lib.put("fees", "Wire fee schedule", f"<h1>International wires</h1><p>{FACT}</p>", [ANA])
    lib.put(
        "desk", "Wire desk hours", "<h1>International wires</h1><p>The wire desk opens at nine on business days.</p>"
    )
    base = await stack.base(KEYWORD)
    ask = "international wire fee"

    async def reply(email: str) -> dict[str, Any]:
        client = stack.as_(email)
        if route == "query":
            return data(await client.post(f"/v1/knowledge-bases/{base.kb_id}/query", json={"question": ask}))
        return data(await client.post("/v1/knowledge-bases/answers", json={"kbIds": [base.kb_id], "question": ask}))

    ana = json.dumps(await reply(ANA))
    assert FACT in ana and "Wire fee schedule" in ana, ana
    asked = len(stack.chat.asked)
    ben = json.dumps(await reply(BEN))
    assert "Wire desk hours" in ben, ben
    assert FACT not in ben and "Wire fee schedule" not in ben, ben
    # The model that writes the answer is sent only the passages Ben may read.
    assert stack.chat.asked[asked:] and FACT not in json.dumps(stack.chat.asked[asked:])


async def test_restricted_documents_do_not_take_the_places_of_the_ones_a_person_may_read(stack: Stack) -> None:
    # Five restricted pages match every term of the question and the open one only three: with one place asked for,
    # a filter run after the places are given out leaves Ben nothing.
    for n in range(5):
        stack.library.put(
            f"r{n}", f"Pay-off schedule {n}", page(f"Pay-off schedule {n}", f"Table {n} of rates."), [ANA]
        )
    stack.library.put(
        "open", "Branch handbook", "<h1>Branch handbook</h1><p>A repayment charge may apply when you clear a loan.</p>"
    )
    base = await stack.base(KEYWORD)
    ana = await stack.search(ANA, base, limit=1)
    assert [p["title"].startswith("Pay-off schedule") for p in ana["passages"]] == [True], ana["passages"]
    assert await stack.titles(BEN, base, limit=1) == {"Branch handbook"}


async def test_a_source_that_lists_nobody_leaves_the_document_to_nobody(stack: Stack) -> None:
    stack.library.put("sealed", "Sealed memo", page("Sealed memo", "No one may read this."), [])
    stack.library.put("handbook", "Branch handbook", page("Branch handbook", "Opening hours are posted."))
    base = await stack.base(KEYWORD)
    # Both people find the page that lists nothing restrictive, so the empty list is what hides the other.
    for email in (ANA, BEN):
        assert await stack.titles(email, base) == {"Branch handbook"}, email


@pytest.mark.parametrize("bytes_differ", [False, True], ids=["same bytes", "other bytes, same text"])
async def test_a_person_removed_at_the_source_loses_the_document_though_its_text_is_unchanged(
    stack: Stack, bytes_differ: bool
) -> None:
    text = page("Escrow memo", "Escrow is analysed every year.")
    stack.library.put("escrow", "Escrow memo", text, [ANA])
    base = await stack.base(KEYWORD)
    assert await stack.titles(ANA, base) == {"Escrow memo"}
    # The library moves the page from Ana's list to Ben's; its text is the same (a trailing newline is cleaned away).
    stack.library.put("escrow", "Escrow memo", text + "\n" if bytes_differ else text, [BEN])
    run = await stack.sync(base.source_id)
    assert (run["counts"]["upserted"], run["counts"]["unchanged"]) == (0, 1), run
    james = stack.as_(JAMES)
    [item] = [
        i for i in data(await james.get(f"/v1/sources/{base.source_id}/items"))["data"] if i["title"] == "Escrow memo"
    ]
    versions = data(await james.get(f"/v1/items/{item['id']}"))["detail"]["versions"]
    assert [v["allowed"] for v in versions] == [[BEN]], versions
    assert await stack.titles(ANA, base) == set()
    assert await stack.titles(BEN, base) == {"Escrow memo"}


async def test_a_restricted_page_read_late_is_still_restricted_when_its_reading_settles(stack: Stack) -> None:
    stack.readings = BusyReadings(stack.files)
    stack.library.put("waiver", "Rate waiver memo", page("Rate waiver memo", "Waivers need a second signature."), [ANA])
    stack.library.put("handbook", "Branch handbook", page("Branch handbook", "Opening hours are posted."))
    base = await stack.base(KEYWORD)
    james = stack.as_(JAMES)
    waiting = data(await james.get(f"/v1/sources/{base.source_id}/items"))["data"]
    assert [i["status"] for i in waiting] == ["processing", "processing"], waiting
    # documents-service finishes both readings after the sync has ended; each page is indexed by its event.
    for item in waiting:
        event = {
            "name": "reading.finished",
            "key": f"reading.finished:{item['fileId']}",
            "teamId": TEAM,
            "payload": {"fileId": item["fileId"]},
        }
        done = await james.post("/v1/events", json=event, headers=documents(stack.tenant, TEAM))
        assert done.status_code == 202 and done.json()["data"]["items"] == 1, done.text
    assert await stack.titles(ANA, base) == {"Rate waiver memo", "Branch handbook"}
    assert await stack.titles(BEN, base) == {"Branch handbook"}


@pytest.mark.parametrize("change", ["same bytes", "other bytes, same text", "new text"])
async def test_a_failed_permission_read_leaves_the_stored_list_in_force(stack: Stack, change: str) -> None:
    text = page("Escrow memo", "Escrow is analysed every year.")
    stack.library.put("escrow", "Escrow memo", text, [ANA])
    base = await stack.base(KEYWORD)
    assert await stack.titles(ANA, base) == {"Escrow memo"}
    # The next fetch of the page succeeds but the library's permission call fails, so it carries no list: not known.
    stack.library.permissions_fail = True
    later = {
        "same bytes": text,
        "other bytes, same text": text + "\n",
        "new text": page("Escrow memo", "Escrow is analysed twice a year."),
    }
    stack.library.put("escrow", "Escrow memo", later[change], [ANA])
    run = await stack.sync(base.source_id)
    assert run["counts"]["upserted"] == (1 if change == "new text" else 0), run
    james = stack.as_(JAMES)
    [item] = data(await james.get(f"/v1/sources/{base.source_id}/items"))["data"]
    versions = data(await james.get(f"/v1/items/{item['id']}"))["detail"]["versions"]
    assert [v.get("allowed") for v in versions if v["status"] == "current"] == [[ANA]], versions
    assert await stack.titles(ANA, base) == {"Escrow memo"}
    assert await stack.titles(BEN, base) == set()


async def test_a_version_the_source_listed_nobody_for_says_so_where_a_documents_versions_are_shown(
    stack: Stack,
) -> None:
    stack.library.put("sealed", "Sealed memo", page("Sealed memo", "No one may read this."), [])
    stack.library.put("handbook", "Branch handbook", page("Branch handbook", "Opening hours are posted."))
    base = await stack.base(KEYWORD)
    james = stack.as_(JAMES)
    shown: dict[str, list[dict[str, Any]]] = {}
    for item in data(await james.get(f"/v1/sources/{base.source_id}/items"))["data"]:
        shown[item["title"]] = data(await james.get(f"/v1/items/{item['id']}"))["detail"]["versions"]
    # A page the source said nothing about has no list to show; one it listed nobody for shows the empty list.
    assert [v.get("allowed") for v in shown["Branch handbook"]] == [None], shown
    assert [v.get("allowed") for v in shown["Sealed memo"]] == [[]], shown
