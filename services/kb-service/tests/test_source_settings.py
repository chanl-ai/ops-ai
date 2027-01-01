"""A source's settings, by failure mode: a setting shown that a sync does not apply, an invalid setting saved, a
source's OCR mode that never reaches its reading, a rule that does not keep an item out of search, a settings save
that approves AI steps, and a settings change nobody is told needs a rebuild."""

from __future__ import annotations

import asyncio
import re
from contextvars import Context
from dataclasses import replace
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.util import await_only

from ops_identity.fastapi import DEV_TEAM
from ops_ingest.models import IngestApproval
from ops_kb import source_settings
from ops_kb.files import KnowledgeFiles
from ops_kb.source_settings import EFFECTS, SourceSettings, defaults, index_key, merged, rebuild_for, wire
from ops_kb.store import KnowledgeStore
from ops_kb.store.knowledge import kb_sources
from ops_kb.tool_sources import Answer
from ops_store.team_scope import acting_as

from . import test_tool_sources as tool_source
from .conftest import kb_client, sync_run, written
from .pdfs import HARDSHIP, RATES, policy_pdf
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_rebuild import finished
from .test_sync import file_source, intakes, upload
from .test_sync_settings import base
from .test_tool_sources import GET, FakeTools

# A client whose sources read through an app, and the app: the fixtures of the tool source tests.
tools, tool_client = tool_source.tools, tool_source.kb

LONG = policy_pdf(
    "Mortgage servicing manual",
    [(f"Section {n}", " ".join(f"Clause {n}.{w} covers escrow, arrears and payment holidays." for w in range(60)))
     for n in range(1, 4)],
)  # fmt: skip


async def chunks_of(client: httpx.AsyncClient, source_id: str) -> list[dict[str, Any]]:
    [item] = data(await client.get(f"/v1/sources/{source_id}/items"))["data"]
    return data(await client.get(f"/v1/items/{item['id']}"))["detail"]["chunks"]


async def test_a_new_file_source_answers_the_settings_a_sync_applies(client: httpx.AsyncClient) -> None:
    src = await file_source(client)
    assert src["parsing"] == {"ocr": "auto", "tables": True, "vision": False, "readAgain": False}
    steps = ["structure", "context_headers", "card"]
    assert src["ingest"]["strategies"] == steps and src["ingest"]["size"] == 400
    # A new file source is cleaned as Add source offers: an uploaded page loses its menus, banner and footer.
    drops: dict[str, Any] = {"furniture": True, "mainContent": True, "siteRepeats": False, "leaveOut": []}
    assert src["cleaning"] == {**drops, "duplicates": "flag"}
    assert src["rules"] == [] and src["metadataMapping"] == []


async def test_a_split_change_is_applied_and_no_rebuild_is_needed_after(client: httpx.AsyncClient) -> None:
    src = await file_source(client)
    await upload(client, src["id"], "manual.pdf", LONG)
    await sync_run(client, src["id"])
    before = await chunks_of(client, src["id"])
    patch = {"ingest": {"strategies": ["fixed"], "size": 120, "overlap": 10}}
    saved = data(await client.patch(f"/v1/sources/{src['id']}", json=patch))
    assert (saved["ingest"]["strategies"], saved["ingest"]["size"], saved["ingest"]["preset"]) == (
        ["fixed"],
        120,
        "custom",
    )
    run = await finished(client, saved["rebuild"]["id"])
    assert run["counts"]["rebuilt"] == 1, run
    after = await chunks_of(client, src["id"])
    assert len(after) > len(before) and max(c["tokens"] for c in after) <= 140, [c["tokens"] for c in after]
    assert data(await client.get(f"/v1/sources/{src['id']}"))["reindexNeeded"] is False


async def test_an_invalid_setting_is_refused_and_nothing_is_saved(client: httpx.AsyncClient) -> None:
    src = await file_source(client)
    bad = await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"size": 200, "overlap": 200}})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_settings", bad.text
    vision = await client.patch(f"/v1/sources/{src['id']}", json={"parsing": {"vision": True}})
    assert vision.status_code == 400 and vision.json()["error"]["code"] == "invalid_settings", vision.text
    assert data(await client.get(f"/v1/sources/{src['id']}"))["ingest"]["overlap"] == 40


async def test_a_rule_whose_value_cannot_be_read_is_refused_and_no_rule_is_saved(client: httpx.AsyncClient) -> None:
    """A date or a size nobody can read fails every later sync when the rule is applied, and an exclude rule on an
    empty title matches every document; each is refused at the save, naming the rule's field."""
    src = await file_source(client)
    for field, value in (("modifiedAfter", "next week"), ("sizeUnder", "big"), ("title", "")):
        rule = {"id": "r1", "kind": "exclude", "field": field, "value": value}
        bad = await client.patch(f"/v1/sources/{src['id']}", json={"rules": [rule]})
        assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_settings", (field, bad.text)
        message = bad.json()["error"]["message"]
        assert "rules" in message and field in message, message
    assert data(await client.get(f"/v1/sources/{src['id']}"))["rules"] == []


async def test_a_save_that_sends_no_rules_leaves_the_saved_rules_as_they_are(client: httpx.AsyncClient) -> None:
    """Rules are replaced only by a save that names them: a save of another setting neither drops nor rewrites them."""
    src = await file_source(client)
    rules = [
        {"id": "r1", "kind": "exclude", "field": "title", "value": "draft"},
        {"id": "r2", "kind": "include", "field": "sizeUnder", "value": "10 MB"},
    ]
    saved = data(await client.patch(f"/v1/sources/{src['id']}", json={"rules": rules}))["rules"]
    assert [(r["id"], r["value"]) for r in saved] == [("r1", "draft"), ("r2", "10 MB")], saved
    data(await client.patch(f"/v1/sources/{src['id']}", json={"aiCeiling": 9.0}))
    shown = data(await client.get(f"/v1/sources/{src['id']}"))
    assert (shown["rules"], shown["aiCeiling"]) == (saved, 9.0), shown


async def test_the_sources_ocr_mode_and_sensitivity_reach_its_reading(engine: AsyncEngine, tenant: str) -> None:
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    readings = LocalReadings(intake)
    asked: list[tuple[str, str | None]] = []
    real = readings.reading

    async def recording(
        tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        asked.append((ocr, pictures))
        return await real(tenant, team, file_id, ocr=ocr)

    readings.reading = recording  # type: ignore[method-assign]
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src = await file_source(client)
        assert (
            data(await client.patch(f"/v1/sources/{src['id']}", json={"parsing": {"ocr": "off"}}))["parsing"]["ocr"]
            == "off"
        )
        await upload(client, src["id"], "hardship.pdf", HARDSHIP)
        await sync_run(client, src["id"])
        assert asked == [("off", "internal")], "page pictures go at the source's sensitivity"
        saved = data(await client.patch(f"/v1/sources/{src['id']}", json={"parsing": {"ocr": "always"}}))
        await finished(client, saved["rebuild"]["id"])
        assert [o for o, _ in asked] == ["off", "always"]


async def test_a_stored_include_rule_with_no_value_removes_no_document(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str
) -> None:
    """A save refuses an include rule with an empty value, but one stored before that check is still read at every
    sync. It matches no title, so read as a rule it leaves every document matching no include rule and the sync
    removes them all; a blank rule says nothing and is skipped."""
    src = await file_source(client)
    await upload(client, src["id"], "hardship.pdf", HARDSHIP)
    await upload(client, src["id"], "rates.pdf", RATES)
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    held = data(await client.get(f"/v1/sources/{src['id']}"))
    blank = {"id": "r1", "kind": "include", "field": "title", "value": ""}
    stored = {k: held[k] for k in ("parsing", "cleaning", "ingest", "metadataMapping")} | {"rules": [blank]}
    await written(
        engine,
        tenant,
        "test: a rule stored before its value was checked",
        sa.update(kb_sources)
        .where(kb_sources.c.tenant_id == tenant, kb_sources.c.id == src["id"])
        .values(settings=stored),
    )
    assert [r["value"] for r in data(await client.get(f"/v1/sources/{src['id']}"))["rules"]] == [""]
    run = data(await client.post(f"/v1/sources/{src['id']}/sync"))
    paths = sorted(i["path"] for i in data(await client.get(f"/v1/sources/{src['id']}/items"))["data"])
    assert (run["counts"]["excluded"], run["counts"]["deleted"], paths) == (0, 0, ["hardship.pdf", "rates.pdf"]), run


async def test_an_exclude_rule_keeps_an_item_out_and_takes_an_indexed_one_out_of_search(
    client: httpx.AsyncClient,
) -> None:
    src = await file_source(client)
    kb = data(
        await client.post(
            "/v1/knowledge-bases",
            json={"name": "Lending", "owner": "james@harborpine.example", "sourceIds": [src["id"]]},
        ),
        201,
    )
    await upload(client, src["id"], "hardship.pdf", HARDSHIP)
    await upload(client, src["id"], "rates.pdf", RATES)
    await sync_run(client, src["id"])
    rule = {"id": "r1", "kind": "exclude", "field": "path", "value": "rates.*"}
    data(await client.patch(f"/v1/sources/{src['id']}", json={"rules": [rule]}))
    run = await sync_run(client, src["id"])
    assert (run["counts"]["excluded"], run["counts"]["deleted"]) == (1, 1), run
    assert any("Exclude rule: path matches rates.*" in line for line in run["log"]), run["log"]
    paths = [i["path"] for i in data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]]
    assert paths == ["hardship.pdf"]
    found = data(
        await client.post(
            "/v1/knowledge-bases/search", json={"kbIds": [kb["id"]], "question": "fixed rate mortgage interest"}
        )
    )
    assert all(p["title"] != "rates.pdf" for p in found["passages"]), found


async def test_a_rewrite_of_passage_details_leaves_another_teams_passages_alone(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str
) -> None:
    """The rewrite reads passages and documents of the caller's team only: asked as another team of the same tenant
    for this team's source, it changes nothing."""
    src = data(
        await client.post("/v1/sources", json={"type": "push", "name": "Handbooks", "collection": "claims"}), 201
    )
    handbook = {"name": "Claims handbook", "text": "A windscreen claim is paid within five working days."}
    item_id = data(await client.post(f"/v1/sources/{src['id']}/items", json=handbook))["item"]["id"]
    store = KnowledgeStore(engine)

    with acting_as("team_lending"):
        await store.update_source(tenant, src["id"], {"collection": "underwriting"})
    with acting_as(DEV_TEAM):
        kept = [str((c.metadata or {}).get("department")) for c in await store.chunks(tenant, item_id)]
        assert kept and set(kept) == {"claims"}, kept
        await store.update_source(tenant, src["id"], {"collection": "underwriting"})
        after = [str((c.metadata or {}).get("department")) for c in await store.chunks(tenant, item_id)]
        assert set(after) == {"underwriting"}, after


async def test_a_changed_collection_or_sensitivity_reaches_the_passages_already_indexed(
    client: httpx.AsyncClient,
) -> None:
    """A passage keeps the department and sensitivity written when it was indexed, so after the source moves a search
    narrowed to its new department finds nothing and one narrowed to the old still answers."""
    kb = data(
        await client.post(
            "/v1/knowledge-bases",
            json={"name": "Claims", "owner": "james@harborpine.example", "retrieval": {"searchMode": "keyword"}},
        ),
        201,
    )
    body = {"type": "push", "name": "Handbooks", "collection": "claims", "sensitivity": "internal", "kbIds": [kb["id"]]}
    src = data(await client.post("/v1/sources", json=body), 201)
    handbook = {
        "name": "Claims handbook",
        "title": "Claims handbook",
        "text": "A windscreen claim is paid within five working days of the repair invoice.",
    }
    put = data(await client.post(f"/v1/sources/{src['id']}/items", json=handbook))
    assert put["item"]["status"] == "indexed", put

    async def found(key: str, value: str) -> set[str]:
        ask = {
            "kbIds": [kb["id"]],
            "question": "windscreen claim repair invoice",
            "filters": {"match": "all", "conditions": [{"key": key, "op": "is", "value": value}]},
        }
        return {p["title"] for p in data(await client.post("/v1/knowledge-bases/search", json=ask))["passages"]}

    async def saved(patch: dict[str, Any]) -> None:
        rebuild = data(await client.patch(f"/v1/sources/{src['id']}", json=patch))["rebuild"]
        if rebuild is not None:
            await finished(client, rebuild["id"])

    assert await found("department", "claims") == {"Claims handbook"}
    assert await found("sensitivity", "internal") == {"Claims handbook"}
    await saved({"collection": "underwriting"})
    assert await found("department", "underwriting") == {"Claims handbook"}
    assert await found("department", "claims") == set()
    await saved({"sensitivity": "confidential"})
    assert await found("sensitivity", "confidential") == {"Claims handbook"}
    assert await found("sensitivity", "internal") == set()


async def test_a_settings_save_never_approves_an_ai_step(client: httpx.AsyncClient) -> None:
    src = await file_source(client)
    patch = {
        "ingest": {"strategies": ["structure", "faq"], "approval": {"status": "approved", "approvedSteps": ["faq"]}}
    }
    saved = data(await client.patch(f"/v1/sources/{src['id']}", json=patch))
    assert saved["ingest"]["approval"]["status"] == "pending" and saved["ingest"]["approval"]["approvedSteps"] == []


async def test_a_plain_headings_split_is_never_named_email_templates(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two presets with the same steps cannot both be read back from them: a source split at its headings, new or
    saved so, shows as Email templates, while a preset whose steps are its own still reads back by name."""
    switch = "OPS_KB_TABLE_ROWS_DEFAULT"

    async def preset_after(client: httpx.AsyncClient, source_id: str, steps: list[str]) -> str:
        saved = data(await client.patch(f"/v1/sources/{source_id}", json={"ingest": {"strategies": steps}}))
        if saved["rebuild"] is not None:
            await finished(client, saved["rebuild"]["id"])
        return str(data(await client.get(f"/v1/sources/{source_id}"))["ingest"]["preset"])

    monkeypatch.setenv(switch, "false")
    async with kb_client(engine, tenant) as client:
        src = await file_source(client)
        shown = data(await client.get(f"/v1/sources/{src['id']}"))["ingest"]
        assert (shown["strategies"], shown["preset"]) == (["structure", "context_headers", "card"], "documents"), shown
    monkeypatch.setenv(switch, "true")
    async with kb_client(engine, tenant) as client:
        manual = ["structure", "context_headers", "parent_child"]
        assert await preset_after(client, src["id"], manual) == "policy_manual"
        assert await preset_after(client, src["id"], ["structure", "context_headers"]) == "custom"


def test_the_card_step_changes_no_piece_and_no_preset() -> None:
    before = defaults("file")
    after = merged(before, {"ingest": {"strategies": [*before.ingest.strategies, "card"]}})
    assert after.ingest.preset == before.ingest.preset, after.ingest.preset
    assert index_key(after) == index_key(before)
    approved = after.ingest.model_copy(update={"approval": IngestApproval(status="approved", approved_steps=["card"])})
    assert index_key(after.model_copy(update={"ingest": approved})) == index_key(before)


@pytest.mark.parametrize(
    "patch",
    [{"parsing": {"tables": False}}, {"metadataMapping": [{"key": "product", "from": "ai:product"}]}],
    ids=["tables", "extract"],
)
def test_a_setting_nothing_acts_on_is_refused_and_one_saved_earlier_blocks_no_other_save(patch: dict[str, Any]) -> None:
    base = defaults("file")
    with pytest.raises(source_settings.InvalidSettings):
        merged(base, patch)
    earlier = SourceSettings.model_validate({**wire(base), **patch})
    again = merged(earlier, {**patch, "ingest": {"size": 300}})
    assert again.ingest.size == 300, again


async def test_a_new_source_joins_short_sections_and_one_made_before_keeps_its_pieces(
    client: httpx.AsyncClient,
) -> None:
    made = data(await client.post("/v1/sources", json={"type": "push", "name": "Plan pages"}), 201)
    assert made["ingest"]["joinSections"] is True, made["ingest"]
    # Saved before the setting existed: it reads as off, and its documents still read as built with its settings.
    held: dict[str, Any] = wire(source_settings.offered("push"))
    del held["ingest"]["joinSections"]
    before = source_settings.stored("push", held)
    assert before.ingest.join_sections is False
    dumped = before.ingest.model_dump(mode="json", exclude={"approval", "join_sections"})
    assert "join_sections" not in source_settings.split_key(before.ingest)
    assert source_settings.split_key(before.ingest).keys() == dumped.keys()
    # A base can keep its new sources from joining.
    kb_id = await base(client, "Rates")
    data(await client.patch(f"/v1/knowledge-bases/{kb_id}", json={"sourceDefaults": {"joinSections": False}}))
    apart = data(await client.post("/v1/sources", json={"type": "push", "name": "Rate notes", "kbIds": [kb_id]}), 201)
    assert apart["ingest"]["joinSections"] is False, apart["ingest"]


# One saved change per setting, as the console's Settings tab sends it; None: it cannot be changed by a save.
CHANGES: dict[str, dict[str, Any] | None] = {
    "parsing.ocr": {"parsing": {"ocr": "always"}},
    "parsing.read_again": {"parsing": {"readAgain": True}},
    "parsing.tables": None,
    "parsing.vision": None,
    "cleaning.furniture": {"cleaning": {"furniture": True}},
    "cleaning.main_content": {"cleaning": {"mainContent": True}},
    "cleaning.site_repeats": {"cleaning": {"siteRepeats": True}},
    "cleaning.duplicates": {"cleaning": {"duplicates": "skip"}},
    "cleaning.leave_out": {"cleaning": {"leaveOut": ["Rated 4.8 by our customers"]}},
    "ingest.preset": {"ingest": {"preset": "custom"}},
    "ingest.strategies": {"ingest": {"strategies": ["fixed"]}},
    "ingest.size": {"ingest": {"size": 600}},
    "ingest.overlap": {"ingest": {"overlap": 20}},
    "ingest.child_size": {"ingest": {"childSize": 100}},
    "ingest.join_sections": {"ingest": {"joinSections": True}},
    "ingest.questions_per_section": {"ingest": {"questionsPerSection": 5}},
    "ingest.columns": {"ingest": {"columns": [{"name": "Rate", "role": "searchable"}]}},
    "ingest.model": {"ingest": {"model": "bank-other"}},
    # Decided on its own route (test_a_settings_save_never_approves_an_ai_step); a save never changes it.
    "ingest.approval": None,
    "rules": {"rules": [{"id": "r1", "kind": "exclude", "field": "path", "value": "drafts/"}]},
    "metadata_mapping": {"metadataMapping": [{"key": "product", "from": "static:mortgage"}]},
    "schedule": {"schedule": {"kind": "daily", "time": "03:00", "tz": "UTC"}},
    "ai_ceiling": {"aiCeiling": 9.0},
    "trust.level": {"trust": {"level": "high"}},
    "trust.rules": {"trust": {"rules": [{"field": "path", "value": "blog/**", "level": "low"}]}},
}


def _leaves(model: type[BaseModel], prefix: str = "") -> list[str]:
    out: list[str] = []
    for name, field in model.model_fields.items():
        kind = field.annotation
        if isinstance(kind, type) and issubclass(kind, BaseModel) and name != "approval":
            out += _leaves(kind, f"{prefix}{name}.")
        else:
            out.append(f"{prefix}{name}")
    return out


def _readers(path: str) -> int:
    """Reads of a source's setting at `path` in kb-service's code outside this module's own validation."""
    pattern = re.compile(rf"(?:settings|settings_of\([^()]*\))\.{re.escape(path)}\b")
    src = Path(source_settings.__file__).parent
    return sum(len(pattern.findall(f.read_text())) for f in src.rglob("*.py") if f.name != "source_settings.py")


def test_every_source_setting_does_what_its_effect_says() -> None:
    """A setting the console saves that nothing reads is the failure. Each effect is checked against the code: a
    `split` change reaches what the pieces are built from, a `read` or `sync` setting has a reader, a `kept` one has
    none and a `label` save changes nothing; a save rebuilds exactly what its effect says."""
    assert sorted(_leaves(SourceSettings)) == sorted(EFFECTS) == sorted(CHANGES)
    base = defaults("files")
    for path, effect in EFFECTS.items():
        readers = _readers(path)
        if effect in ("read", "sync"):
            assert readers > 0, f"{path}: nothing reads it"
        elif effect == "kept":
            assert readers == 0, f"{path} is read; say where it applies"
        if (patch := CHANGES[path]) is None:
            continue
        after = merged(base, patch)
        stored, pieces = wire(after) != wire(base), index_key(after) != index_key(base)
        assert stored == (effect != "label"), f"{path}: a save stored={stored}"
        assert pieces == (effect == "split"), f"{path}: the pieces depend on it={pieces}"
        assert rebuild_for(base, after) == {"read": "read", "split": "split"}.get(effect, "none"), path


@pytest.mark.parametrize("run", ["sync", "full", "rebuild"])
async def test_a_sensitivity_saved_while_documents_are_written_reaches_those_written_after_it(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch, run: str
) -> None:
    """A sync and a rebuild read the source once, when they start. A sensitivity saved before they finish must still
    be the one on every passage, including those of the documents written after the save."""
    src = (await file_source(client))["id"]
    stored = [
        (await intakes[client].put("t", DEV_TEAM, body, name=name, mime="application/pdf", actor="james")).file_id
        for name, body in (("hardship.pdf", HARDSHIP), ("rates.pdf", RATES), ("servicing.pdf", LONG))
    ]
    data(await client.post(f"/v1/sources/{src}/files", json={"fileIds": stored}))
    if run != "sync":
        await sync_run(client, src)
    written = 0

    def saving_before_the_second(original: Any) -> Any:
        async def write(store: KnowledgeStore, *args: Any, **kwargs: Any) -> Any:
            nonlocal written
            written += 1
            if written == 2:
                data(await client.patch(f"/v1/sources/{src}", json={"sensitivity": "confidential"}))
            return await original(store, *args, **kwargs)

        return write

    for method in ("index_version", "reindex"):
        monkeypatch.setattr(KnowledgeStore, method, saving_before_the_second(getattr(KnowledgeStore, method)))
    if run == "rebuild":
        patch = {"ingest": {"strategies": ["fixed"], "size": 120, "overlap": 10}}
        saved = data(await client.patch(f"/v1/sources/{src}", json=patch))
        await finished(client, saved["rebuild"]["id"])
    else:
        await sync_run(client, src, json={"full": run == "full"})

    items = data(await client.get(f"/v1/sources/{src}/items"))["data"]
    store = KnowledgeStore(engine)
    with acting_as(DEV_TEAM):
        held = {
            i["title"]: {str((p.metadata or {}).get("sensitivity")) for p in await store.chunks(tenant, i["id"])}
            for i in items
        }
    assert written == 3 and set(map(frozenset, held.values())) == {frozenset({"confidential"})}, (written, held)


async def test_a_save_holds_the_sources_documents_in_one_trip(client: httpx.AsyncClient, engine: AsyncEngine) -> None:
    """The save holds the source's row while it holds its documents. One trip each, a large source on SQL Server
    keeps a sync waiting for minutes."""
    src = (await file_source(client))["id"]
    for name, body in (("hardship.pdf", HARDSHIP), ("rates.pdf", RATES)):
        await upload(client, src, name, body)
    await sync_run(client, src)
    sent: list[tuple[int, bool]] = []

    def seen(_c: object, _cursor: object, statement: str, parameters: Any, context: Any, many: bool) -> None:
        if re.match(r"UPDATE kb_items SET title=", statement):
            sent.append((len(parameters) if many else 1, bool(context.execution_options.get("ops_in_one_trip"))))

    event.listen(engine.sync_engine, "before_cursor_execute", seen)
    try:
        data(await client.patch(f"/v1/sources/{src}", json={"sensitivity": "confidential"}))
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", seen)
    assert sent == [(2, True)], sent


async def test_a_new_version_leaves_the_documents_key_columns_out_of_its_write(
    client: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    """An UPDATE that names a foreign key column, even unchanged, has SQL Server read the source's row after taking the
    document's: the reverse of the order a save of the source takes them in."""
    src = (await file_source(client))["id"]
    await upload(client, src, "policy.pdf", HARDSHIP)
    await sync_run(client, src)
    await upload(client, src, "policy.pdf", RATES)
    named: list[set[str]] = []

    def seen(_c: object, _cursor: object, statement: str, *_: object) -> None:
        if written := re.match(r"UPDATE kb_items SET (.*?) WHERE", statement, re.DOTALL):
            named.append(set(re.findall(r"(\w+)=", written[1])))

    event.listen(engine.sync_engine, "before_cursor_execute", seen)
    try:
        await sync_run(client, src)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", seen)
    assert any("digest" in columns for columns in named), named
    assert [columns & {"tenant_id", "id", "source_id"} for columns in named] == [set()] * len(named), named


async def sensitivity_of(engine: AsyncEngine, tenant: str, item_id: str) -> set[str]:
    with acting_as(DEV_TEAM):
        found = await KnowledgeStore(engine).chunks(tenant, item_id)
    return {str((p.metadata or {}).get("sensitivity")) for p in found}


async def push_source(client: httpx.AsyncClient) -> tuple[str, dict[str, str], str]:
    """A source that takes documents sent to it, with one document: its address, the document and its id."""
    body = {"type": "push", "name": "Rate desk", "collection": "Cards", "sensitivity": "internal"}
    url = f"/v1/sources/{data(await client.post('/v1/sources', json=body), 201)['id']}"
    rate = {"name": "fixed-30", "title": "Thirty-year fixed", "text": "The thirty-year fixed rate is 6.1 percent."}
    return url, rate, data(await client.post(f"{url}/items", json=rate))["item"]["id"]


async def test_an_approved_change_takes_the_details_of_the_version_it_approves(
    tool_client: httpx.AsyncClient, tools: FakeTools, engine: AsyncEngine, tenant: str
) -> None:
    """A held version may be classified higher than the one answering. Once approved, its passages say so too."""
    real, level = tools.call, {"ka2": "internal"}

    async def call(tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        got = await real(tenant_id, team_id, tool, args, act=act)
        if tool == GET and args["id"] in level and isinstance(got.output, dict):
            return replace(got, output={**got.output, "metadata": {"Classification": level[args["id"]]}})
        return got

    tools.call = call  # type: ignore[method-assign]
    body = {
        "type": "tool",
        "name": "Salesforce articles",
        "sensitivity": "internal",
        "config": {"plugin": "opsai.salesforce", "source": "articles"},
        "metadataMapping": [{"key": "sensitivity", "from": "field:Classification"}],
    }
    src = data(await tool_client.post("/v1/sources", json=body), 201)
    await base(tool_client, "Help", sourceIds=[src["id"]], sync={"changes": "review"})
    await tool_source.sync(tool_client, src["id"])
    item = (await tool_source.items(tool_client, src["id"]))["Report a lost card"]["id"]
    assert await sensitivity_of(engine, tenant, item) == {"internal"}
    level["ka2"] = "restricted"
    tools.articles["ka2"] |= {"updated_at": "2026-10-09T09:00:00Z", "body": "<p>Call the fraud desk on 4411.</p>"}
    await tool_source.sync(tool_client, src["id"])
    [held] = data(await tool_client.get("/v1/knowledge-changes", params={"view": "open"}))["data"]
    data(await tool_client.post("/v1/knowledge-changes/decide", json={"ids": [held["id"]], "decision": "approve"}))

    assert await sensitivity_of(engine, tenant, item) == {"restricted"}


async def test_a_sensitivity_and_a_collection_saved_at_once_both_reach_the_passages(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two people save one source together. Both saves read the source before either writes."""
    url, _, item = await push_source(client)
    original = KnowledgeStore.update_source
    other: list[int] = []

    async def write(store: KnowledgeStore, *args: Any, **kwargs: Any) -> Any:
        if not other:
            other.append(1)
            data(await client.patch(url, json={"sensitivity": "restricted"}))
        return await original(store, *args, **kwargs)

    monkeypatch.setattr(KnowledgeStore, "update_source", write)
    data(await client.patch(url, json={"collection": "Lending"}))

    with acting_as(DEV_TEAM):
        held = [dict(p.metadata or {}) for p in await KnowledgeStore(engine).chunks(tenant, item)]
    assert {(p["department"], p["sensitivity"]) for p in held} == {("Lending", "restricted")}, held


async def test_a_save_that_arrives_while_passages_are_written_waits_and_reaches_them(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str
) -> None:
    """The write has read the source and not yet written. A save that could slip in here would leave the passages
    with the value from before it."""
    url, rate, item = await push_source(client)
    saving: list[asyncio.Task[httpx.Response]] = []

    def arrive(_c: object, _cursor: object, statement: str, *_: object) -> None:
        if not saving and re.match(r"UPDATE kb_items SET .*digest=", statement, re.DOTALL):
            save = client.patch(url, json={"sensitivity": "confidential"})
            # Its own context: it must not join the write's transaction or acting team.
            saving.append(asyncio.get_running_loop().create_task(save, context=Context()))
            await_only(asyncio.wait(saving, timeout=3))

    event.listen(engine.sync_engine, "before_cursor_execute", arrive)
    try:
        data(await client.post(f"{url}/items", json={**rate, "text": "The thirty-year fixed rate is 5.9 percent."}))
        [saved] = saving
        data(await saved)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", arrive)

    assert await sensitivity_of(engine, tenant, item) == {"confidential"}


def described(tools: FakeTools, metadata: dict[str, dict[str, str]]) -> None:
    """The app answers each article named with these metadata, read again at every call."""
    real = tools.call

    async def call(tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        got = await real(tenant_id, team_id, tool, args, act=act)
        if tool == GET and args["id"] in metadata and isinstance(got.output, dict):
            return replace(got, output={**got.output, "metadata": dict(metadata[args["id"]])})
        return got

    tools.call = call  # type: ignore[method-assign]


async def details_of(engine: AsyncEngine, tenant: str, item_id: str, *keys: str) -> set[tuple[str, ...]]:
    with acting_as(DEV_TEAM):
        found = await KnowledgeStore(engine).chunks(tenant, item_id)
    return {tuple(str((p.metadata or {}).get(k)) for k in keys) for p in found}


async def mapped_source(client: httpx.AsyncClient, *mapped: tuple[str, str]) -> str:
    """A synced article source mapping each detail named from a field of the article: its id."""
    body = {
        "type": "tool",
        "name": "Salesforce articles",
        "sensitivity": "internal",
        "config": {"plugin": "opsai.salesforce", "source": "articles"},
        "metadataMapping": [{"key": key, "from": f"field:{field}"} for key, field in mapped],
    }
    source_id = data(await client.post("/v1/sources", json=body), 201)["id"]
    await tool_source.sync(client, source_id)
    return source_id


async def served_again(
    client: httpx.AsyncClient, tools: FakeTools, engine: AsyncEngine, tenant: str, added: str
) -> None:
    """An article is served again with new details and the same text, `added` appended to its markup."""
    fields = {"ka2": {"Classification": "internal", "Region": "east"}}
    described(tools, fields)
    source_id = await mapped_source(client, ("sensitivity", "Classification"), ("region", "Region"))
    item = (await tool_source.items(client, source_id))["Report a lost card"]["id"]
    assert await details_of(engine, tenant, item, "sensitivity", "region") == {("internal", "east")}

    fields["ka2"] = {"Classification": "restricted"}
    tools.articles["ka2"]["updated_at"] = "2026-10-09T09:00:00Z"
    tools.articles["ka2"]["body"] += added
    await tool_source.sync(client, source_id)

    assert await details_of(engine, tenant, item, "sensitivity", "region") == {("restricted", "None")}

    fields["ka2"] = {}
    tools.articles["ka2"]["updated_at"] = "2026-10-10T09:00:00Z"
    tools.articles["ka2"]["body"] += added
    await tool_source.sync(client, source_id)

    # With no details left, the source's own apply.
    assert await details_of(engine, tenant, item, "sensitivity", "region") == {("internal", "None")}


async def test_new_details_with_the_same_file_reach_the_passages(
    tool_client: httpx.AsyncClient, tools: FakeTools, engine: AsyncEngine, tenant: str
) -> None:
    await served_again(tool_client, tools, engine, tenant, "")


async def test_new_details_with_the_same_text_after_cleaning_reach_the_passages(
    tool_client: httpx.AsyncClient, tools: FakeTools, engine: AsyncEngine, tenant: str
) -> None:
    # Markup the cleaning drops: the bytes differ and the text does not.
    await served_again(tool_client, tools, engine, tenant, "<!-- served again -->")


async def test_a_saved_owner_reaches_the_passages(client: httpx.AsyncClient, engine: AsyncEngine, tenant: str) -> None:
    url, _, item = await push_source(client)
    data(await client.patch(url, json={"owner": "ana@harborpine.example"}))
    assert await details_of(engine, tenant, item, "owner") == {("ana@harborpine.example",)}


async def test_a_save_rewrites_passages_holding_long_and_short_details(
    tool_client: httpx.AsyncClient, tools: FakeTools, engine: AsyncEngine, tenant: str
) -> None:
    """One batch writes them all, and a database's driver sizes a batch from what it is given."""
    long = "regional desk " * 400
    described(tools, {x: {"Notes": long if x == "ka2" else "short"} for x in tools.articles})
    source_id = await mapped_source(tool_client, ("notes", "Notes"))
    titles = {a["title"] for a in tools.articles.values()}  # an attachment has no details of its own
    found = await tool_source.items(tool_client, source_id)
    ids = [row["id"] for title, row in found.items() if title in titles]

    data(await tool_client.patch(f"/v1/sources/{source_id}", json={"sensitivity": "confidential"}))

    held = {d for x in ids for d in await details_of(engine, tenant, x, "sensitivity", "notes")}
    assert held == {("confidential", "short"), ("confidential", long.strip())}, {(s, len(n)) for s, n in held}
