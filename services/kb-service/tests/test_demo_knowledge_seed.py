"""The banker demo's knowledge seed against kb-service in process: the rendered PDFs index by page and
section, each base belongs to its owner, every covered demo question clears the retrieval floor and the uncovered
one gets no passage, and version 2 of the fee schedule replaces version 1."""

from __future__ import annotations

import contextlib
import importlib.util
import json
import sys
from contextlib import AbstractContextManager
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM
from ops_kb.agents import StaticAgents
from ops_kb.files import FilesServiceIntake, KnowledgeFiles
from ops_kb.search import HybridRetriever
from ops_kb.seed import seed_demo
from ops_kb.service import KnowledgeService, Who
from ops_kb.store import KnowledgeStore
from ops_store import isolation

from .conftest import kb_client, run_end
from .files_fake import FakeFilesService
from .readings_fake import LocalReadings


def seeding(tenant: str) -> AbstractContextManager[object]:
    """The tenant scope the dev seed runs in at start-up (__main__.DEMO_SEED): no request sets one."""
    return isolation.tenant_wide("test: the dev seed acts for its tenant, as at start-up", tenant_id=tenant)


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "seed_demo_knowledge.py"


def seed_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("seed_demo_knowledge", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_rendering_is_byte_identical_across_runs() -> None:
    seed = seed_module()
    text = (seed.SEED / "fee-schedule-v1.md").read_text()
    assert seed.render(text, "Fee Schedule") == seed.render(text, "Fee Schedule")


def test_a_harness_gets_owner_headers_from_one_token_or_dev() -> None:
    seed = seed_module()
    assert seed.owner_headers(token="t")[seed.PRIYA] == {"Authorization": "Bearer t"}
    # Dev headers name each base's team, so its files go into the Files of the team that owns the source.
    dev = seed.owner_headers(dev=True)
    assert dev[seed.PRIYA] == {"X-Dev-User": seed.PRIYA, "X-Team-Id": "team_ops"}, dev
    with pytest.raises(ValueError, match="token or dev"):
        seed.owner_headers()


async def test_the_seed_indexes_both_bases_for_their_owners_and_clears_the_floor(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    seed = seed_module()
    pdfs = seed.render_all()
    assert {p.name for p in pdfs.values()} == {
        "retail-product-sheet.pdf",
        "branch-operations-manual.pdf",
        "fee-schedule-v1.pdf",
        "fee-schedule-v2.pdf",
    }
    files = KnowledgeFiles(tmp_path)
    async with (
        kb_client(engine, tenant, email=seed.JAMES, files=files) as james,
        kb_client(engine, tenant, email=seed.PRIYA, files=files) as priya,
    ):

        async def store(_kb: httpx.AsyncClient, name: str, body: bytes) -> str:
            return (await files.put(tenant, DEV_TEAM, body, name=name, mime="application/pdf", actor="seed")).file_id

        seeded = await seed.seed({seed.JAMES: james, seed.PRIYA: priya}, store, pdfs)
        retail = (await james.get(f"/v1/knowledge-bases/{seeded.retail_kb}")).json()["data"]
        branch = (await priya.get(f"/v1/knowledge-bases/{seeded.branch_kb}")).json()["data"]
        assert (retail["owner"], branch["owner"]) == (seed.JAMES, seed.PRIYA)
        assert retail["health"] == "healthy" and branch["health"] == "healthy"
        # Sections became pages: a fee answer cites the fee schedule's page and section.
        answers = await seed.ask({seed.JAMES: james, seed.PRIYA: priya}, seeded)
        assert all(a["ok"] for a in answers), answers
        # A question no base covers finds nothing; every covered one (the rate, minimum balance and fee too) is cited.
        assert [a["score"] is None for a in answers] == [not covered for _, _, covered in seed.QUESTIONS]
        wire = next(a for a in answers if "wire" in a["question"])
        assert wire["cites"] and wire["cites"].startswith("Fee Schedule p.")
        # A second run reuses the bases and sources: nothing new, and the sync says unchanged.
        again = await seed.seed({seed.JAMES: james, seed.PRIYA: priya}, store, pdfs)
        assert (again.retail_kb, again.branch_kb) == (seeded.retail_kb, seeded.branch_kb)
        listed = (await james.get("/v1/knowledge-bases", params={"pageSize": 50})).json()["data"]["data"]
        assert sorted(b["name"] for b in listed) == ["Branch operations", "Retail products"]
        # Version 2 replaces version 1 under the same file name, and the fee answer moves to it.
        run = await seed.replace_fee_schedule(priya, store, seeded, pdfs["fee-schedule-v2"].read_bytes())
        assert run["status"] == "success" and run["counts"]["upserted"] == 1, run
        after = (
            await james.post(
                f"/v1/knowledge-bases/{seeded.branch_kb}/query", json={"question": "fee for an outgoing wire transfer"}
            )
        ).json()["data"]
        # No answer model runs here, so the passages are the evidence: version 2's fee is cited, version 1's is not.
        cited = " ".join(c["snippet"] for c in after["citations"])
        assert "35.00" in cited and "30.00" not in cited, cited
        changes = (await priya.get("/v1/knowledge-changes")).json()["data"]["data"]
        assert any("Fee Schedule changed from v1 to v2" in c["summary"] for c in changes), changes


async def test_each_question_is_asked_by_the_team_that_owns_its_base() -> None:
    """Each question is asked by its base's owner, who writes and reads that base."""
    seed = seed_module()
    asked: dict[str, set[str]] = {seed.JAMES: set(), seed.PRIYA: set()}

    def owner_of(email: str) -> httpx.AsyncClient:
        def answer(request: httpx.Request) -> httpx.Response:
            asked[email].add(request.url.path.split("/")[3])
            return httpx.Response(200, json={"success": True, "data": {"chunks": [], "citations": []}})

        return httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://kb")

    seeded = seed.Seeded("kb_retail", "kb_branch", "src_retail", "src_manual", "src_fees")
    async with owner_of(seed.JAMES) as james, owner_of(seed.PRIYA) as priya:
        await seed.ask({seed.JAMES: james, seed.PRIYA: priya}, seeded)
    assert asked == {seed.JAMES: {"kb_retail"}, seed.PRIYA: {"kb_branch"}}, asked


async def test_a_dev_start_seeds_both_bases_under_the_ids_the_agents_name(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """The FAQ agents' seed names kb_retail_products and kb_branch_operations; the bases must exist under those ids,
    indexed, after a start, and a second start must change nothing."""
    store = KnowledgeStore(engine)
    service = KnowledgeService(
        store,
        KnowledgeFiles(tmp_path),
        HybridRetriever(engine),
        StaticAgents(),
        readings=LocalReadings(KnowledgeFiles(tmp_path)),
    )
    with seeding(tenant):
        assert await seed_demo(service, tenant) == ["kb_retail_products", "kb_branch_operations"]
        assert await seed_demo(service, tenant) == [], "a second start adds nothing"
        await store.remove_base(tenant, "kb_retail_products", by="j.richardson@harborpine.example")
        assert await seed_demo(service, tenant) == [], "a demo base someone retired is not brought back"
    other = f"{tenant}_hand"
    with seeding(other):
        await service.create_base(
            Who(other, "j.richardson@harborpine.example", "team_ops"),
            {"name": "Retail products", "owner": "j.richardson@harborpine.example"},
        )
        assert await seed_demo(service, other) == ["kb_branch_operations"], (
            "a base of the same name made by hand is left as it is"
        )
    agents_seed = json.loads((Path(__file__).parents[2] / "agents-service" / "seed" / "chat_agents.json").read_text())
    named = {a["id"]: a["default_kb_ids"] for a in agents_seed if a["id"] in ("ag_advisor", "ag_policy")}
    assert named == {"ag_advisor": ["kb_retail_products"], "ag_policy": ["kb_branch_operations"]}
    async with kb_client(engine, tenant, email="j.richardson@harborpine.example", files=KnowledgeFiles(tmp_path)) as c:
        # The base is the operations team's, as ag_policy is: a turn searches only its own team's bases.
        ops = {"X-Team-Id": "team_ops"}
        # The seed queues each source's first sync; the worker this client runs reads them.
        with seeding(tenant):
            sources = await store.sources(tenant)
        for source in sources:
            listed = await c.get(f"/v1/sources/{source.id}/runs", headers=ops)
            runs: list[dict[str, Any]] = listed.json()["data"]["data"] if listed.status_code == 200 else []
            for run in runs:
                await run_end(c, run, ops)
        question = {"question": "fee for an outgoing wire transfer"}
        answer = (await c.post("/v1/knowledge-bases/kb_branch_operations/query", json=question, headers=ops)).json()[
            "data"
        ]
    assert answer["citations"] and answer["citations"][0]["page"], answer


async def test_a_dev_start_leaves_a_persons_source_of_a_demo_sources_name_alone(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """The seed reused any source of a demo source's name, uploading into it as the demo owner; a
    different owner raised Forbidden and stopped kb-service starting. The base is skipped and the source untouched."""
    store = KnowledgeStore(engine)
    service = KnowledgeService(
        store,
        KnowledgeFiles(tmp_path),
        HybridRetriever(engine),
        StaticAgents(),
        readings=LocalReadings(KnowledgeFiles(tmp_path)),
    )
    with seeding(tenant):
        mine = await service.create_source(
            Who(tenant, "m.okafor@harborpine.example", "team_ops"),
            {"type": "file", "name": "Fee schedule", "collection": "Mine", "owner": "m.okafor@harborpine.example"},
        )
        assert await seed_demo(service, tenant) == ["kb_retail_products"]
        row = next(s for s in await store.sources(tenant) if s.id == mine["id"])
    assert row.file_ids == [] and row.owner == "m.okafor@harborpine.example", row


async def test_a_start_on_a_new_file_store_uploads_the_demo_files_again(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """The shared stack moved kb-service from its own store to files-service, so the demo sources held file
    ids the new store had never seen and every sync failed. The next start uploads the demo files again."""
    store = KnowledgeStore(engine)
    retriever = HybridRetriever(engine)
    old, new = KnowledgeFiles(tmp_path / "before"), KnowledgeFiles(tmp_path / "after")
    before = KnowledgeService(store, old, retriever, StaticAgents(), readings=LocalReadings(old))
    after = KnowledgeService(store, new, retriever, StaticAgents(), readings=LocalReadings(new))
    with seeding(tenant):
        assert await seed_demo(before, tenant) == ["kb_retail_products", "kb_branch_operations"]
        assert await seed_demo(after, tenant) == ["kb_retail_products", "kb_branch_operations"]
        assert await seed_demo(after, tenant) == [], "a second start on the new store changes nothing"
        sources = await store.sources(tenant)
    for s in sources:
        assert len(s.file_ids) == 1, s
        await after.files.read(tenant, "team_ops", s.file_ids[0])


async def test_a_dev_start_on_a_scanning_file_store_seeds_the_bases_and_keeps_their_files(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """With files-service scanning (hook mode) the demo files are pending when the seed writes them; the seed must
    still make both bases, each source keeping its file for the sync after the scan."""
    fake = FakeFilesService()
    files = FilesServiceIntake(fake.client())
    service = KnowledgeService(
        KnowledgeStore(engine),
        files,
        HybridRetriever(engine),
        StaticAgents(),
        readings=LocalReadings(KnowledgeFiles(tmp_path)),
    )
    with seeding(tenant):
        assert await seed_demo(service, tenant) == ["kb_retail_products", "kb_branch_operations"]
        sources = await service.store.sources(tenant)
    assert sources and all(len(s.file_ids) == 1 for s in sources), sources


# The script's own command line, with kb-service, files-service, agents-service and tools-service answered at the
# network edge by one handler that says yes to everything and records where each request went.
STACK = ["--kb", "http://kb.test", "--files", "http://files.test", "--agents", "http://agents.test", "--dev"]
SAYS_YES: dict[str, Any] = {
    "id": "x1",
    "data": [],
    "pagination": {"hasNext": False},
    "status": "success",
    "counts": {},
    "file": {"id": "f1"},
    "fileId": "f1",
    "uploadUrl": "http://files.test/put",
    "headers": {},
    "chunks": [],
    "citations": [],
    "version": 1,
    "digest": "d1",
    "spec": {},
    "system": "bank",
    "endpoint": "https://api.bank.test",
    "operations": [],
    "versions": [],
}
ADVISOR_SPEC = ("PUT", "agents.test", "/v1/agents/ag_advisor/spec")


class Wire:
    """Answers every request yes, except those to host `refuse`, which get 401; `sent` is (method, host, path) each."""

    def __init__(self, refuse: str | None = None) -> None:
        self.sent: list[tuple[str, str, str]] = []
        self.refuse = refuse

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.sent.append((request.method, request.url.host, request.url.path))
        if request.url.host == self.refuse:
            return httpx.Response(401, json={"success": False, "error": {"code": "unauthorized", "message": "no"}})
        return httpx.Response(
            200 if request.method in ("GET", "PUT") else 201, json={"success": True, "data": SAYS_YES}
        )


CLIENT = httpx.AsyncClient


def run_seed(monkeypatch: pytest.MonkeyPatch, wire: Wire, *argv: str) -> None:
    """seed_demo_knowledge.py's main() with `argv` after STACK, every request answered by `wire`."""

    def at_the_edge(**kw: Any) -> httpx.AsyncClient:
        return CLIENT(transport=httpx.MockTransport(wire), **kw)

    monkeypatch.setattr(httpx, "AsyncClient", at_the_edge)
    monkeypatch.setattr(sys, "argv", ["seed_demo_knowledge.py", *STACK, *argv])
    seed_module().main()


def test_the_bank_step_runs_on_a_local_tools_service_and_writes_nothing_to_another(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The bank step carries the dev bank key, so it runs only against a tools-service on this machine; a named
    address elsewhere (a deployed stack, set up by its own deploy) gets no secret and no module, says so, and the
    agents are wired as before."""
    local, elsewhere = Wire(), Wire()
    # The local step ends in the bank module's set-up, which this handler cannot finish: only its start is read.
    with contextlib.suppress(SystemExit):
        run_seed(monkeypatch, local, "--tools", "http://127.0.0.1:8721")
    assert ("POST", "127.0.0.1", "/v1/secrets") in local.sent, local.sent
    capsys.readouterr()

    run_seed(monkeypatch, elsewhere, "--tools", "http://tools.example.test:8720")
    assert [s for s in elsewhere.sent if s[1] == "tools.example.test"] == [], elsewhere.sent
    assert ADVISOR_SPEC in elsewhere.sent, elsewhere.sent
    said = capsys.readouterr()
    assert "skipped" in f"{said.out} {said.err}".lower(), said


def test_without_tools_the_seed_leaves_the_bank_module_to_its_caller(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The use-case stack sets the bank module up in its own step and calls the seed with no --tools; the seed then
    sends nothing to a tools-service (a default address would be another stack's) and wires the agents."""
    wire = Wire(refuse="127.0.0.1")
    run_seed(monkeypatch, wire)
    assert [s for s in wire.sent if s[1] == "127.0.0.1"] == [], wire.sent
    assert ADVISOR_SPEC in wire.sent, wire.sent


def test_a_tools_service_that_refuses_stops_the_seed_before_any_agent_is_saved(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With the bank module unreachable the agents would be wired without search_customers and the person left with a
    422 from agents-service; the run stops instead, naming what tools-service answered."""
    wire = Wire(refuse="127.0.0.1")
    with pytest.raises(SystemExit) as stopped:
        run_seed(monkeypatch, wire, "--tools", "http://127.0.0.1:8721")
    printed = capsys.readouterr()
    said = f"{stopped.value.code} {printed.out} {printed.err}"
    assert "401" in said, said
    assert ADVISOR_SPEC not in wire.sent, wire.sent
